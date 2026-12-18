"""
Kåres langtidsminne – lag 1 (working memory)

Loggfører alle interaksjoner til SQLite asynkront (fire-and-forget).
Blokkerer aldri svar-stien.

Databasefil: /kaare/state/memory/interactions.db

Skjema:
  interactions  – én rad per tur (prompt → svar + utfall)
  feedback      – oppdateres når bruker reagerer (positiv/negativ)
"""

from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
from datetime import UTC, datetime

from kaare_core import receipts
from kaare_core.crypto import decrypt_text, encrypt_text
from kaare_core.paths import ktsb_root
from kaare_core.session_keys import get_session_key_sync, resolve_key_sync
from kaare_core.storage import sqlite_files

logger = logging.getLogger(__name__)

DB_PATH = ktsb_root() / "state/memory/interactions.db"

USER_GLOBAL = "global"

_ENC_PREFIX = "ENC:"


def _enc(user_id: str, text: str, allow_system_key: bool = False) -> str:
    """Encrypt text for LTM storage using session key. Returns ENC:<blob> if key available, else plaintext.

    allow_system_key=True (P87): confirmed background callers only — see
    session_keys.py::resolve_key_sync() for the interactive/GUI-facing restriction.
    """
    if not text or user_id == USER_GLOBAL:
        return text
    try:
        key = resolve_key_sync(user_id, allow_system_key=allow_system_key)
        if key is None:
            return text
        return _ENC_PREFIX + encrypt_text(text, key)
    except Exception:
        return text


def _dec(user_id: str, text: str, allow_system_key: bool = False) -> str:
    """Decrypt ENC:-prefixed LTM text using session key. Returns [kryptert] if no session, plaintext if not encrypted.

    allow_system_key=True (P87): confirmed background callers only — see
    session_keys.py::resolve_key_sync() for the interactive/GUI-facing restriction.
    """
    if not text or not text.startswith(_ENC_PREFIX):
        return text
    try:
        key = resolve_key_sync(user_id, allow_system_key=allow_system_key)
        if key is None:
            return "[kryptert]"
        return decrypt_text(text[len(_ENC_PREFIX) :], key)
    except Exception:
        logger.warning("LTM: decrypt failed for user %s", user_id)
        return "[kryptert]"


def _dec_row(row: dict, fields: list) -> dict:
    """Decrypt named fields in a result row using its own user_id."""
    uid = row.get("user_id", USER_GLOBAL)
    for f in fields:
        if row.get(f):
            row[f] = _dec(uid, row[f])
    return row


# P146: episode status values and the reserved floor key in ltm_cursors.
EPISODE_OK = "ok"
EPISODE_MIXED = "mixed"
EPISODE_SUPERSEDED = "superseded"
LTM_CURSOR_FLOOR = "*"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS interactions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT    NOT NULL,
    user_id     TEXT    NOT NULL DEFAULT 'global',
    prompt      TEXT    NOT NULL,
    source      TEXT    DEFAULT '',
    intent      TEXT    DEFAULT '',
    entity_id   TEXT    DEFAULT '',
    action      TEXT    DEFAULT '',
    response    TEXT    NOT NULL DEFAULT '',
    outcome     TEXT    DEFAULT 'unknown',
    feedback    TEXT    DEFAULT 'unknown',
    model_used  TEXT    DEFAULT '',
    repaired    INTEGER DEFAULT 0,
    confidence  REAL    DEFAULT 0.5,
    rid         TEXT    NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_interactions_ts ON interactions(ts);
CREATE INDEX IF NOT EXISTS idx_interactions_rid ON interactions(rid);
CREATE INDEX IF NOT EXISTS idx_interactions_user_id ON interactions(user_id);
CREATE INDEX IF NOT EXISTS idx_interactions_intent ON interactions(intent);
CREATE INDEX IF NOT EXISTS idx_interactions_feedback ON interactions(feedback);

-- Verifikasjonshistorikk: ett vindu per gang Kåre spør brukeren om bekreftelse.
-- from_id/to_id peker på interaksjon-IDer som dekkes av dette vinduet.
-- verdict: 'pending' → Kåre har spurt, ingen svar ennå
--          'confirmed' → bruker bekreftet at det gikk bra
--          'denied'    → bruker sa det ikke stemte
CREATE TABLE IF NOT EXISTS verifications (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_asked          TEXT    NOT NULL,
    ts_answered       TEXT,
    user_id           TEXT    NOT NULL DEFAULT 'global',
    from_id           INTEGER NOT NULL,
    to_id             INTEGER NOT NULL,
    unverified_count  INTEGER DEFAULT 0,
    verdict           TEXT    DEFAULT 'pending',
    user_text         TEXT    DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_verifications_verdict ON verifications(verdict);
CREATE INDEX IF NOT EXISTS idx_verifications_user_id ON verifications(user_id);
CREATE INDEX IF NOT EXISTS idx_verifications_ts ON verifications(ts_asked);

-- Episodisk lag: LLM-komprimerte sammendrag av N interaksjoner.
-- Nattjobben fyller denne tabellen. Grunnlag for fremtidig Qdrant-indeksering.
CREATE TABLE IF NOT EXISTS episodes (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_created        TEXT    NOT NULL,
    user_id           TEXT    NOT NULL DEFAULT 'global',
    from_id           INTEGER NOT NULL,
    to_id             INTEGER NOT NULL,
    interaction_count INTEGER DEFAULT 0,
    narrative         TEXT    NOT NULL,
    topics            TEXT    DEFAULT '',
    confidence        REAL    DEFAULT 0.5,
    status            TEXT    NOT NULL DEFAULT 'ok'
);

CREATE INDEX IF NOT EXISTS idx_episodes_ts ON episodes(ts_created);
CREATE INDEX IF NOT EXISTS idx_episodes_user_id ON episodes(user_id);

-- P146: how far the nightjob has compressed each user's interactions into episodes. The row '*' is the floor
-- set once at upgrade (the last row the old cross-user loop covered); a user without a row starts there.
CREATE TABLE IF NOT EXISTS ltm_cursors (
    user_id     TEXT    PRIMARY KEY,
    last_id     INTEGER NOT NULL,
    ts_updated  TEXT    NOT NULL DEFAULT ''
);

-- Daily compressed summary of the STM (short-term memory) — one row per user per day.
-- Generated by the nightjob at 03:00 and loaded into STM at API startup.
CREATE TABLE IF NOT EXISTS stm_daily_summary (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    date              TEXT    NOT NULL,
    user_id           TEXT    NOT NULL DEFAULT 'global',
    summary           TEXT    NOT NULL,
    interaction_count INTEGER DEFAULT 0,
    ts_created        TEXT    NOT NULL,
    UNIQUE(date, user_id)
);

-- P150: a day the nightjob deliberately skipped (nobody talked to Kåre) — so every day has a row: a summary or a skip.
-- `date` follows stm_daily_summary (the night it ran); `covers` is the day it is about.
CREATE TABLE IF NOT EXISTS stm_daily_skipped (
    date       TEXT PRIMARY KEY,
    covers     TEXT NOT NULL,
    reason     TEXT NOT NULL,
    ts_created TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_stm_daily_summary_date ON stm_daily_summary(date);
CREATE INDEX IF NOT EXISTS idx_stm_daily_summary_user_date ON stm_daily_summary(date, user_id);

-- Intern agent-kommunikasjon: loggfører alle meldinger mellom agenter.
CREATE TABLE IF NOT EXISTS agent_messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT    NOT NULL,
    rid         TEXT    DEFAULT '',
    user_id     TEXT    NOT NULL DEFAULT 'global',
    from_agent  TEXT    NOT NULL,
    to_agent    TEXT    NOT NULL,
    query       TEXT    NOT NULL,
    response    TEXT    NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_agent_messages_ts ON agent_messages(ts);
CREATE INDEX IF NOT EXISTS idx_agent_messages_rid ON agent_messages(rid);

-- Fallback sessions: logged each time the main 27B model was unreachable.
-- Kåre and Miss Kåre can query this to reflect on system reliability.
CREATE TABLE IF NOT EXISTS fallback_sessions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_start    TEXT    NOT NULL,
    ts_end      TEXT    NOT NULL,
    turn_count  INTEGER DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_fallback_sessions_ts ON fallback_sessions(ts_start);
"""

# Nøkkelord som tyder på at brukeren er misfornøyd
_NEGATIVE_PHRASES = [
    "nei",
    "feil",
    "ikke det",
    "galt",
    "feil enhet",
    "stopp",
    "ikke riktig",
    "det var ikke",
    "mener ikke",
    "mente ikke",
]

# Nøkkelord som tyder på at brukeren er fornøyd
_POSITIVE_PHRASES = [
    "takk",
    "perfekt",
    "bra",
    "supert",
    "riktig",
    "akkurat",
    "ja takk",
    "stemmer",
    "korrekt",
    "flott",
]


def _has_phrase(text: str, phrases: list[str]) -> bool:
    """Whole words only: «bra» is not in «brannalarmen», «nei» not in «neida» (rid-1794859092971)."""
    return any(re.search(rf"(?<!\w){re.escape(ph)}(?!\w)", text) for ph in phrases)


def _utc_ts() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _get_conn() -> sqlite3.Connection:
    """Åpner tilkobling med WAL-modus (trygg for concurrent access)."""
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite_files.connect(str(DB_PATH), check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    """Legg til nye kolonner og fiks constraints i eksisterende database uten å miste data."""

    def cols(table: str) -> set:
        return {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}

    def table_exists(name: str) -> bool:
        return bool(
            conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (name,)
            ).fetchone()
        )

    changed = False
    existing_int = cols("interactions")
    if existing_int and "user_id" not in existing_int:
        conn.execute("ALTER TABLE interactions ADD COLUMN user_id TEXT NOT NULL DEFAULT 'global'")
        changed = True
    # P118 B0: request id, so an interaction row can be joined to its trace (get_trace(rid)).
    if existing_int and "rid" not in existing_int:
        conn.execute("ALTER TABLE interactions ADD COLUMN rid TEXT NOT NULL DEFAULT ''")
        changed = True

    existing_ver = cols("verifications")
    if existing_ver and "user_id" not in existing_ver:
        conn.execute("ALTER TABLE verifications ADD COLUMN user_id TEXT NOT NULL DEFAULT 'global'")
        changed = True

    existing_ep = cols("episodes")
    if existing_ep and "user_id" not in existing_ep:
        conn.execute("ALTER TABLE episodes ADD COLUMN user_id TEXT NOT NULL DEFAULT 'global'")
        changed = True
    # P146: 'ok' | 'mixed' (several users' rows in one episode, from before P146) | 'superseded' (re-compressed).
    # Readers only ever use 'ok' episodes.
    if existing_ep and "status" not in existing_ep:
        conn.execute("ALTER TABLE episodes ADD COLUMN status TEXT NOT NULL DEFAULT 'ok'")
        changed = True

    # Migrate stm_daily_summary: UNIQUE(date) → UNIQUE(date, user_id)
    if table_exists("stm_daily_summary"):
        indexes = {
            row[1] for row in conn.execute("PRAGMA index_list(stm_daily_summary)").fetchall()
        }
        if "idx_stm_daily_summary_user_date" not in indexes:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS stm_daily_summary_new (
                    id                INTEGER PRIMARY KEY AUTOINCREMENT,
                    date              TEXT    NOT NULL,
                    user_id           TEXT    NOT NULL DEFAULT 'global',
                    summary           TEXT    NOT NULL,
                    interaction_count INTEGER DEFAULT 0,
                    ts_created        TEXT    NOT NULL,
                    UNIQUE(date, user_id)
                );
                INSERT INTO stm_daily_summary_new (date, user_id, summary, interaction_count, ts_created)
                    SELECT date, user_id, summary, interaction_count, ts_created
                    FROM stm_daily_summary;
                DROP TABLE stm_daily_summary;
                ALTER TABLE stm_daily_summary_new RENAME TO stm_daily_summary;
                CREATE INDEX IF NOT EXISTS idx_stm_daily_summary_date ON stm_daily_summary(date);
                CREATE INDEX IF NOT EXISTS idx_stm_daily_summary_user_date ON stm_daily_summary(date, user_id);
            """)
            changed = True

    if changed:
        conn.commit()


def _init_db() -> None:
    """Oppretter tabeller hvis de ikke finnes, og kjører migration."""
    conn = _get_conn()
    try:
        _migrate(conn)  # legg til manglende kolonner FØR schema-script
        conn.executescript(_SCHEMA)
        # P146: the per-user compression floor, set once — on an upgrade the last row the old loop covered,
        # on a fresh install 0. Never moved afterwards.
        conn.execute(
            "INSERT OR IGNORE INTO ltm_cursors (user_id, last_id, ts_updated) "
            "SELECT ?, COALESCE(MAX(to_id), 0), ? FROM episodes",
            (LTM_CURSOR_FLOOR, datetime.now(UTC).isoformat(timespec="seconds")),
        )
        conn.commit()
    finally:
        conn.close()


def ensure_schema() -> None:
    """Create/migrate the LTM tables. For processes that write episodes without a LongTermMemory (the nightjob)."""
    _init_db()


def hidden_episode_ids() -> set[int]:
    """Ids of episodes no reader may use (status other than 'ok', P146). Empty set on any error."""
    conn = _get_conn()
    try:
        return {r[0] for r in conn.execute("SELECT id FROM episodes WHERE status != ?", (EPISODE_OK,))}
    except Exception as e:
        logger.warning("hidden_episode_ids failed: %s", e)
        return set()
    finally:
        conn.close()


class LongTermMemory:
    """
    Asynkron langtidsminne-logger.

    Bruk:
        ltm = LongTermMemory()
        interaction_id = await ltm.log_interaction(prompt=..., source=..., ...)
        await ltm.update_response(interaction_id, response=..., outcome=...)
        await ltm.update_feedback(interaction_id, feedback="positive")

    Alt skrives i bakgrunnen – blokkerer aldri svar-stien.
    """

    def __init__(self) -> None:
        _init_db()
        self._last_id: dict[str, int | None] = {}  # per user_id
        self._last_prompt: dict[str, str] = {}  # per user_id

    # -----------------------------------------------------------------------
    # Skriving (asynkron, fire-and-forget)
    # -----------------------------------------------------------------------

    async def log_interaction(
        self,
        *,
        prompt: str,
        user_id: str = USER_GLOBAL,
        source: str = "",
        intent: str = "",
        entity_id: str = "",
        action: str = "",
        model_used: str = "",
        rid: str = "",
    ) -> int | None:
        """
        Logger en ny interaksjon. Returnerer interaction_id.
        Skrives asynkront – kast ikke bort tid på å vente.
        """
        try:
            interaction_id = await asyncio.get_event_loop().run_in_executor(
                None,
                self._write_interaction,
                prompt,
                user_id,
                source,
                intent,
                entity_id,
                action,
                model_used,
                rid,
            )
            self._last_id[user_id] = interaction_id
            self._last_prompt[user_id] = prompt
            return interaction_id
        except Exception as e:
            logger.warning("LTM: log_interaction feilet: %s", e)
            return None

    def _write_interaction(
        self,
        prompt: str,
        user_id: str,
        source: str,
        intent: str,
        entity_id: str,
        action: str,
        model_used: str,
        rid: str = "",
    ) -> int:
        uid = user_id or USER_GLOBAL
        conn = _get_conn()
        try:
            cur = conn.execute(
                """INSERT INTO interactions
                   (ts, user_id, prompt, source, intent, entity_id, action, model_used, outcome, feedback, rid)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', 'unknown', ?)""",
                (
                    _utc_ts(),
                    uid,
                    _enc(uid, prompt or ""),
                    source or "",
                    intent or "",
                    entity_id or "",
                    action or "",
                    model_used or "",
                    rid or "",
                ),
            )
            conn.commit()
            return cur.lastrowid
        finally:
            conn.close()

    def mark_interactions(self, ids: list[int], verdict: str, user_id: str = USER_GLOBAL) -> int:
        """
        Sets feedback and confidence on specific interactions.
        verdict: 'verified' | 'denied' | 'test'
        Returns number of rows updated.
        """
        if not ids:
            return 0
        confidence_map = {"verified": 0.9, "denied": 0.1, "test": 0.0}
        feedback_map = {"verified": "verified", "denied": "denied_general", "test": "test"}
        new_confidence = confidence_map.get(verdict, 0.5)
        new_feedback = feedback_map.get(verdict, verdict)
        conn = _get_conn()
        try:
            placeholders = ",".join("?" * len(ids))
            cur = conn.execute(
                f"UPDATE interactions SET feedback=?, confidence=?"
                f" WHERE id IN ({placeholders}) AND user_id=?",
                [new_feedback, new_confidence, *ids, user_id],
            )
            conn.commit()
            return cur.rowcount
        finally:
            conn.close()

    async def update_response(
        self,
        interaction_id: int | None,
        *,
        response: str,
        outcome: str,  # 'success' | 'error' | 'clarification' | 'llm_fallback' | 'vlm' | 'test'
        intent: str = "",
        entity_id: str = "",
        action: str = "",
        repaired: bool = False,
        model_used: str = "",
    ) -> None:
        """Oppdaterer rad med svar og utfall. Kalles etter at svar er klart."""
        if interaction_id is None:
            return
        try:
            await asyncio.get_event_loop().run_in_executor(
                None,
                self._write_response,
                interaction_id,
                response,
                outcome,
                intent,
                entity_id,
                action,
                repaired,
                model_used,
            )
        except Exception as e:
            logger.warning("LTM: update_response feilet: %s", e)

    def _write_response(
        self,
        interaction_id: int,
        response: str,
        outcome: str,
        intent: str,
        entity_id: str,
        action: str,
        repaired: bool,
        model_used: str,
    ) -> None:
        conn = _get_conn()
        try:
            row = conn.execute(
                "SELECT user_id FROM interactions WHERE id=?", (interaction_id,)
            ).fetchone()
            uid = row[0] if row else USER_GLOBAL
            conn.execute(
                """UPDATE interactions SET
                   response=?, outcome=?, intent=COALESCE(NULLIF(?, ''), intent),
                   entity_id=COALESCE(NULLIF(?, ''), entity_id),
                   action=COALESCE(NULLIF(?, ''), action),
                   repaired=?, model_used=COALESCE(NULLIF(?, ''), model_used)
                   WHERE id=?""",
                (
                    _enc(uid, response or ""),
                    outcome or "unknown",
                    intent or "",
                    entity_id or "",
                    action or "",
                    1 if repaired else 0,
                    model_used or "",
                    interaction_id,
                ),
            )
            conn.commit()
        finally:
            conn.close()

    async def log_fallback_session(
        self,
        *,
        ts_start: str,
        ts_end: str,
        turn_count: int,
    ) -> None:
        """Log a completed 9B fallback session to LTM (fire-and-forget)."""
        try:
            await asyncio.get_event_loop().run_in_executor(
                None,
                self._write_fallback_session,
                ts_start,
                ts_end,
                turn_count,
            )
        except Exception as e:
            logger.warning("LTM: log_fallback_session feilet: %s", e)

    def _write_fallback_session(self, ts_start: str, ts_end: str, turn_count: int) -> None:
        conn = _get_conn()
        try:
            conn.execute(
                "INSERT INTO fallback_sessions (ts_start, ts_end, turn_count) VALUES (?, ?, ?)",
                (ts_start, ts_end, turn_count),
            )
            conn.commit()
        finally:
            conn.close()

    async def update_feedback(
        self,
        interaction_id: int | None,
        *,
        feedback: str,  # 'positive' | 'negative' | 'neutral'
    ) -> None:
        """Oppdaterer feedback-felt på en eksisterende interaksjon."""
        if interaction_id is None:
            return
        try:
            await asyncio.get_event_loop().run_in_executor(
                None,
                self._write_feedback,
                interaction_id,
                feedback,
            )
        except Exception as e:
            logger.warning("LTM: update_feedback feilet: %s", e)

    def _write_feedback(self, interaction_id: int, feedback: str) -> None:
        conn = _get_conn()
        try:
            conn.execute(
                "UPDATE interactions SET feedback=? WHERE id=?",
                (feedback, interaction_id),
            )
            conn.commit()
        finally:
            conn.close()

    # -----------------------------------------------------------------------
    # Feedback-deteksjon
    # -----------------------------------------------------------------------

    def detect_verification_response(self, prompt: str) -> str | None:
        """
        Sjekker om prompten er et svar på en verifikasjonsforespørsel.
        Bruker konkrete fraser som ikke kan misforstås som action-feedback.

        Returnerer 'confirmed', 'denied', eller None.
        """
        if not prompt:
            return None
        p = prompt.lower().strip()

        _confirmed = [
            "det virker",
            "det er riktig",
            "det er sant",
            "stemmer bra",
            "fungerer bra",
            "ja det stemmer",
        ]
        _denied = [
            "ikke helt",
            "nei faktisk",
            "stemmer ikke",
            "det stemmer ikke",
            "fungerer ikke bra",
        ]

        if any(phrase in p for phrase in _denied):
            return "denied"
        if any(phrase in p for phrase in _confirmed):
            return "confirmed"
        return None

    def detect_feedback_signal(self, prompt: str, user_id: str = USER_GLOBAL, *, answering: bool = False) -> str | None:
        """
        Sjekker om en ny prompt inneholder signal om forrige svar.
        Returnerer 'positive', 'negative', eller None.

        Kalles FØR ny interaksjon logges, mens _last_id peker på forrige for denne brukeren.

        answering=True (the user is answering a card, a verification or a question Kåre asked): no marking — «nei,
        det var en annen» is an answer, not a complaint (rid-1794859092971). Phrases match whole words only. This word
        list is a November stopgap; it is to be replaced (BUG-log 2026-11-16).
        """
        if answering or not prompt or not self._last_id.get(user_id):
            return None

        p = prompt.lower().strip()

        # Negativ: bruker korrigerer eller klager
        if _has_phrase(p, _NEGATIVE_PHRASES):
            return "negative"

        # Gjentakelse: veldig lik forrige prompt (bruker prøver igjen)
        last_prompt = self._last_prompt.get(user_id, "")
        if last_prompt:
            prev = last_prompt.lower().strip()
            # Enkel likhet: mer enn 60% av ordene er felles
            prev_words = set(prev.split())
            curr_words = set(p.split())
            if prev_words and curr_words:
                overlap = len(prev_words & curr_words) / max(len(prev_words), len(curr_words))
                if overlap > 0.6 and p != prev:
                    return "negative"

        # Positiv: bruker bekrefter
        if _has_phrase(p, _POSITIVE_PHRASES):
            return "positive"

        return None

    # -----------------------------------------------------------------------
    # Søk og lesing
    # -----------------------------------------------------------------------

    def search_interactions(
        self, query: str, limit: int = 8, user_id: str | None = None
    ) -> list[dict]:
        """
        Keyword search in interaction history. See search_interactions_ranked().
        user_id=None searches across all users (admin endpoint only).
        """
        return self.search_interactions_ranked(query, limit=limit, user_id=user_id)["hits"]

    def search_interactions_ranked(
        self,
        query: str,
        limit: int = 8,
        user_id: str | None = None,
        allow_system_key: bool = False,
    ) -> dict:
        """
        Keyword search over prompt, response, entity_id and action.

        Rows are decrypted BEFORE matching — most user rows are stored as ENC:<blob>, so
        filtering in SQL would only ever see ciphertext (N18). A row matches if at least one
        keyword is found; hits are ranked by number of distinct keywords matched, then newest.

        user_id given → only that user's rows + global rows. user_id=None → all users
        (admin endpoint only). Rows whose key is not available stay '[kryptert]' and
        never match.

        Returns {"hits": [...], "total": <number of matching rows>}.
        """
        if not query or not query.strip():
            return {"hits": [], "total": 0}

        keywords = list(
            dict.fromkeys(w.strip().lower() for w in query.split() if len(w.strip()) > 2)
        )
        if not keywords:
            return {"hits": [], "total": 0}

        conn = _get_conn()
        try:
            sql = (
                "SELECT id, ts, user_id, prompt, intent, entity_id, action, "
                "response, outcome, feedback, confidence FROM interactions"
            )
            params: list = []
            if user_id is not None:
                sql += " WHERE user_id IN (?, ?)"
                params.extend([user_id, USER_GLOBAL])
            sql += " ORDER BY id DESC"
            cur = conn.execute(sql, params)
            cols = [c[0] for c in cur.description]
            raw_rows = cur.fetchall()
        finally:
            conn.close()

        # Resolve each user's key once per search — a missing key would otherwise mean one
        # failed attempt + warning per row (thousands per search).
        keys: dict[str, bytes | None] = {}
        failed = 0

        def dec(uid: str, text: str) -> str:
            nonlocal failed
            if not text.startswith(_ENC_PREFIX):
                return text
            if uid not in keys:
                try:
                    keys[uid] = resolve_key_sync(uid, allow_system_key=allow_system_key)
                except Exception:
                    keys[uid] = None
            if keys[uid] is None:
                return "[kryptert]"
            try:
                return decrypt_text(text[len(_ENC_PREFIX) :], keys[uid])
            except Exception:
                failed += 1
                return "[kryptert]"

        scored: list[tuple[int, int, dict]] = []
        for raw in raw_rows:
            row = dict(zip(cols, raw, strict=False))
            uid = row.get("user_id") or USER_GLOBAL
            for f in ("prompt", "response"):
                row[f] = dec(uid, row[f] or "")
            haystack = " ".join(
                (row.get(f) or "") for f in ("prompt", "response", "entity_id", "action")
            ).lower()
            score = sum(1 for kw in keywords if kw in haystack)
            if score:
                row["matched_keywords"] = score
                scored.append((score, row["id"], row))

        if failed:
            logger.warning("LTM search: %d encrypted fields could not be decrypted", failed)
        scored.sort(key=lambda s: (s[0], s[1]), reverse=True)
        return {"hits": [s[2] for s in scored[:limit]], "total": len(scored)}

    def get_recent(self, limit: int = 20, user_id: str | None = None) -> list[dict]:
        """
        Henter siste N interaksjoner.
        user_id=None returnerer alle brukere.
        """
        conn = _get_conn()
        try:
            if user_id is not None:
                cur = conn.execute(
                    """SELECT id, ts, user_id, rid, prompt, intent, entity_id, action, response, outcome, feedback
                       FROM interactions WHERE user_id = ? ORDER BY id DESC LIMIT ?""",
                    (user_id, limit),
                )
            else:
                cur = conn.execute(
                    """SELECT id, ts, user_id, rid, prompt, intent, entity_id, action, response, outcome, feedback
                       FROM interactions ORDER BY id DESC LIMIT ?""",
                    (limit,),
                )
            cols = [c[0] for c in cur.description]
            rows = [dict(zip(cols, row, strict=False)) for row in cur.fetchall()]
            return [_dec_row(r, ["prompt", "response"]) for r in rows]
        finally:
            conn.close()

    def owns_rid(self, user_id: str, rid: str) -> bool:
        """J30b: does this request (rid) belong to this user? Exact match on interactions.rid. Never raises (False)."""
        if not user_id or not rid:
            return False
        try:
            conn = _get_conn()
            try:
                return conn.execute("SELECT 1 FROM interactions WHERE user_id = ? AND rid = ? LIMIT 1",
                                    (user_id, rid)).fetchone() is not None
            finally:
                conn.close()
        except Exception:
            return False

    async def log_agent_message(
        self,
        *,
        from_agent: str,
        to_agent: str,
        query: str,
        response: str,
        rid: str = "",
        user_id: str = USER_GLOBAL,
    ) -> None:
        try:
            await asyncio.get_event_loop().run_in_executor(
                None,
                self._write_agent_message,
                from_agent,
                to_agent,
                query,
                response,
                rid,
                user_id,
            )
        except Exception as e:
            logger.warning("LTM: log_agent_message feilet: %s", e)

    def _write_agent_message(
        self,
        from_agent: str,
        to_agent: str,
        query: str,
        response: str,
        rid: str,
        user_id: str,
    ) -> None:
        uid = user_id or USER_GLOBAL
        conn = _get_conn()
        try:
            conn.execute(
                """INSERT INTO agent_messages
                   (ts, rid, user_id, from_agent, to_agent, query, response)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    _utc_ts(),
                    rid or "",
                    uid,
                    from_agent or "",
                    to_agent or "",
                    _enc(uid, query or ""),
                    _enc(uid, response or ""),
                ),
            )
            conn.commit()
        finally:
            conn.close()

    def get_agent_messages(self, limit: int = 50) -> list[dict]:
        """Structural log only — no query/response content (privacy: N07)."""
        conn = _get_conn()
        try:
            cur = conn.execute(
                """SELECT id, ts, rid, user_id, from_agent, to_agent
                   FROM agent_messages ORDER BY id DESC LIMIT ?""",
                (limit,),
            )
            cols = [c[0] for c in cur.description]
            return [dict(zip(cols, row, strict=False)) for row in cur.fetchall()]
        finally:
            conn.close()

    def get_stats(self) -> dict:
        """Enkel statistikk — nyttig for debugging."""
        conn = _get_conn()
        try:
            total = conn.execute("SELECT COUNT(*) FROM interactions").fetchone()[0]
            by_outcome = conn.execute(
                "SELECT outcome, COUNT(*) FROM interactions GROUP BY outcome"
            ).fetchall()
            by_feedback = conn.execute(
                "SELECT feedback, COUNT(*) FROM interactions GROUP BY feedback"
            ).fetchall()
            return {
                "total": total,
                "by_outcome": dict(by_outcome),
                "by_feedback": dict(by_feedback),
            }
        finally:
            conn.close()

    # -----------------------------------------------------------------------
    # Verifikasjon
    # -----------------------------------------------------------------------

    def count_unverified_since_last(self, user_id: str = USER_GLOBAL) -> tuple[int, int, int]:
        """
        Teller interaksjoner med outcome=success og feedback=unknown
        siden siste verifikasjonsvindu for denne brukeren.

        Returnerer (antall_ubekreftede, from_id, to_id).
        """
        conn = _get_conn()
        try:
            row = conn.execute(
                "SELECT to_id FROM verifications WHERE user_id=? ORDER BY id DESC LIMIT 1",
                (user_id,),
            ).fetchone()
            after_id = row[0] if row else 0

            cur = conn.execute(
                """SELECT COUNT(*), MIN(id), MAX(id) FROM interactions
                   WHERE id > ? AND user_id = ? AND outcome = 'success' AND feedback = 'unknown'""",
                (after_id, user_id),
            )
            count, from_id, to_id = cur.fetchone()
            return (count or 0, from_id or 0, to_id or 0)
        finally:
            conn.close()

    def open_verification(
        self, from_id: int, to_id: int, count: int, user_id: str = USER_GLOBAL
    ) -> int | None:
        """
        Oppretter en verifikasjonsrad med verdict='pending'.
        Returnerer verifikasjons-ID.
        """
        conn = _get_conn()
        try:
            cur = conn.execute(
                """INSERT INTO verifications (ts_asked, user_id, from_id, to_id, unverified_count, verdict)
                   VALUES (?, ?, ?, ?, ?, 'pending')""",
                (_utc_ts(), user_id, from_id, to_id, count),
            )
            conn.commit()
            return cur.lastrowid
        except Exception as e:
            logger.warning("LTM: open_verification feilet: %s", e)
            return None
        finally:
            conn.close()

    def close_verification(self, verification_id: int, verdict: str, user_text: str = "") -> None:
        """
        Oppdaterer verifikasjonsvinduet med brukerens svar.
        verdict: 'confirmed' | 'denied'
        Justerer confidence på interaksjonene i vinduet.
        """
        conn = _get_conn()
        try:
            uid_row = conn.execute(
                "SELECT user_id FROM verifications WHERE id=?", (verification_id,)
            ).fetchone()
            uid = uid_row[0] if uid_row else USER_GLOBAL
            conn.execute(
                """UPDATE verifications
                   SET verdict=?, ts_answered=?, user_text=?
                   WHERE id=?""",
                (verdict, _utc_ts(), _enc(uid, user_text), verification_id),
            )
            # Juster confidence på interaksjonene i vinduet
            new_confidence = 0.9 if verdict == "confirmed" else 0.1
            row = conn.execute(
                "SELECT from_id, to_id FROM verifications WHERE id=?",
                (verification_id,),
            ).fetchone()
            if row:
                conn.execute(
                    """UPDATE interactions SET confidence=?
                       WHERE id BETWEEN ? AND ? AND outcome='success' AND feedback='unknown'""",
                    (new_confidence, row[0], row[1]),
                )
                # Merk feedback på samme vindu
                new_feedback = "verified" if verdict == "confirmed" else "denied_general"
                conn.execute(
                    """UPDATE interactions SET feedback=?
                       WHERE id BETWEEN ? AND ? AND outcome='success' AND feedback='unknown'""",
                    (new_feedback, row[0], row[1]),
                )
            conn.commit()
        except Exception as e:
            logger.warning("LTM: close_verification feilet: %s", e)
        finally:
            conn.close()

    def get_pending_verification(self, user_id: str = USER_GLOBAL) -> dict | None:
        """Returnerer åpent verifikasjonsvindu for denne brukeren, eller None."""
        conn = _get_conn()
        try:
            row = conn.execute(
                """SELECT id, ts_asked, from_id, to_id, unverified_count
                   FROM verifications WHERE verdict='pending' AND user_id=?
                   ORDER BY id DESC LIMIT 1""",
                (user_id,),
            ).fetchone()
            if not row:
                return None
            return {
                "id": row[0],
                "ts_asked": row[1],
                "from_id": row[2],
                "to_id": row[3],
                "count": row[4],
            }
        finally:
            conn.close()

    def count_unverified(self, user_id: str = USER_GLOBAL) -> dict:
        """Total unverified interactions for a user plus the timestamp span they cover."""
        conn = _get_conn()
        try:
            n, first_ts, last_ts = conn.execute(
                """SELECT COUNT(*), MIN(ts), MAX(ts) FROM interactions
                   WHERE user_id = ? AND outcome = 'success' AND feedback = 'unknown'""",
                (user_id,),
            ).fetchone()
            return {"total": n or 0, "first_ts": first_ts or "", "last_ts": last_ts or ""}
        finally:
            conn.close()

    def get_unverified_interactions(
        self,
        user_id: str = USER_GLOBAL,
        limit: int = 10,
        offset: int = 0,
        newest_first: bool = False,
    ) -> list[dict]:
        """
        Returns unverified interactions (feedback='unknown', outcome='success').
        Default oldest first so reviews progress chronologically; the memory tool passes
        newest_first=True so Kåre sees recent turns first (N18).
        """
        order = "DESC" if newest_first else "ASC"
        conn = _get_conn()
        try:
            rows = conn.execute(
                f"""SELECT id, ts, prompt, response FROM interactions
                   WHERE user_id = ? AND outcome = 'success' AND feedback = 'unknown'
                   ORDER BY id {order}
                   LIMIT ? OFFSET ?""",
                (user_id, limit, offset),
            ).fetchall()
            return [
                {
                    "id": r[0],
                    "ts": r[1],
                    "prompt": _dec(user_id, r[2])[:200],
                    "response": _dec(user_id, r[3])[:300],
                }
                for r in rows
            ]
        finally:
            conn.close()

    def get_verification_stats(self) -> dict:
        """Statistikk over verifikasjonshistorikk."""
        conn = _get_conn()
        try:
            total = conn.execute("SELECT COUNT(*) FROM verifications").fetchone()[0]
            by_verdict = dict(
                conn.execute(
                    "SELECT verdict, COUNT(*) FROM verifications GROUP BY verdict"
                ).fetchall()
            )
            avg_confidence = conn.execute(
                "SELECT AVG(confidence) FROM interactions WHERE confidence != 0.5"
            ).fetchone()[0]
            return {
                "total_verifications": total,
                "by_verdict": by_verdict,
                "avg_confidence_verified": round(avg_confidence, 3) if avg_confidence else None,
            }
        finally:
            conn.close()


# Singleton – deles av hele prosessen
_ltm: LongTermMemory | None = None


def get_ltm() -> LongTermMemory:
    global _ltm
    if _ltm is None:
        _ltm = LongTermMemory()
    return _ltm


# ---------------------------------------------------------------------------
# STM daily summary – standalone helpers (used by nightjob + api startup)
# ---------------------------------------------------------------------------


def save_daily_summary(
    date: str,
    summary: str,
    interaction_count: int,
    user_id: str = USER_GLOBAL,
    allow_system_key: bool = False,
) -> None:
    """Save a daily STM summary. Called by the nightjob at 03:00 (unattended — pass allow_system_key=True)."""
    conn = _get_conn()
    try:
        conn.execute(
            """INSERT OR REPLACE INTO stm_daily_summary (date, user_id, summary, interaction_count, ts_created)
               VALUES (?, ?, ?, ?, ?)""",
            (
                date,
                user_id,
                _enc(user_id, summary, allow_system_key=allow_system_key),
                interaction_count,
                datetime.now(UTC).isoformat(timespec="seconds"),
            ),
        )
        conn.commit()
        receipts.log_saved("stm_daily_summary", where="interactions.db", refs=[f"{user_id}:{date}"])
    except Exception as e:
        logger.warning("save_daily_summary failed: %s", e)
    finally:
        conn.close()


def summary_dates() -> set[str] | None:
    """Every date with at least one STM daily summary (any user). A summary is dated the night it was made and covers the
    day before. None on any error — the caller then prunes nothing (P150, D2)."""
    try:
        conn = _get_conn()
        try:
            return {r[0] for r in conn.execute("SELECT DISTINCT date FROM stm_daily_summary")}
        finally:
            conn.close()
    except Exception as e:
        logger.warning("summary_dates failed: %s", e)
        return None


def save_daily_skip(date: str, covers: str, reason: str) -> None:
    """Record that the night `date` made no daily summary for `covers`, and why (P150). Idempotent. Never raises."""
    conn = _get_conn()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO stm_daily_skipped (date, covers, reason, ts_created) VALUES (?, ?, ?, ?)",
            (date, covers, reason, datetime.now(UTC).isoformat(timespec="seconds")),
        )
        conn.commit()
        receipts.log_saved("stm_daily_skip", where="interactions.db", refs=[date])
    except Exception as e:
        logger.warning("save_daily_skip failed: %s", e)
    finally:
        conn.close()


def skipped_dates() -> set[str] | None:
    """Every night that recorded a skipped summary. None on any error — the caller then prunes nothing."""
    try:
        conn = _get_conn()
        try:
            return {r[0] for r in conn.execute("SELECT date FROM stm_daily_skipped")}
        finally:
            conn.close()
    except Exception as e:
        logger.warning("skipped_dates failed: %s", e)
        return None


def interaction_dates() -> set[str] | None:
    """Every UTC date with at least one interaction — a day without any has nothing to summarise (the night job skips
    its summary). None on any error — the caller then prunes nothing (P150)."""
    try:
        conn = _get_conn()
        try:
            return {r[0] for r in conn.execute("SELECT DISTINCT substr(ts, 1, 10) FROM interactions")}
        finally:
            conn.close()
    except Exception as e:
        logger.warning("interaction_dates failed: %s", e)
        return None


def load_latest_daily_summary(user_id: str = USER_GLOBAL, allow_system_key: bool = False) -> str:
    """Return the most recent STM daily summary for a user, or empty string.

    allow_system_key=True: for the API-startup restore path (unattended, no live session).
    """
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT summary FROM stm_daily_summary WHERE user_id = ? ORDER BY date DESC LIMIT 1",
            (user_id,),
        ).fetchone()
        return _dec(user_id, row[0], allow_system_key=allow_system_key) if row else ""
    except Exception as e:
        logger.warning("load_latest_daily_summary failed: %s", e)
        return ""
    finally:
        conn.close()


def load_recent_daily_summaries(
    days: int = 3, allow_system_key: bool = False, user_id: str | None = None
) -> list[dict]:
    """Return the last N daily summaries as list of {date, summary, interaction_count}.

    With user_id, only that user's rows are returned. Callers that build context for one
    user (the reflection meeting) must pass it — otherwise another user's summaries, decrypted
    with the system key, end up in that user's meeting.
    """
    conn = _get_conn()
    try:
        if user_id is not None:
            rows = conn.execute(
                """SELECT date, user_id, summary, interaction_count
                   FROM stm_daily_summary
                   WHERE user_id = ?
                   ORDER BY date DESC LIMIT ?""",
                (user_id, days),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT date, user_id, summary, interaction_count
                   FROM stm_daily_summary
                   ORDER BY date DESC LIMIT ?""",
                (days,),
            ).fetchall()
        return [
            {
                "date": r[0],
                "summary": _dec(r[1], r[2], allow_system_key=allow_system_key),
                "count": r[3],
            }
            for r in rows
        ]
    except Exception as e:
        logger.warning("load_recent_daily_summaries failed: %s", e)
        return []
    finally:
        conn.close()


def migrate_user_ltm(user_id: str) -> int:
    """Encrypt all plaintext LTM rows for a user using their current session key.

    Must be called while the user has an active session (session key in RAM).
    Idempotent — rows already prefixed with ENC: are skipped.
    Returns number of rows encrypted. Fires quickly for system accounts.
    """
    if user_id == USER_GLOBAL:
        return 0
    key = get_session_key_sync(user_id)
    if key is None:
        logger.info("LTM migrate: no session key for %s — skipping", user_id)
        return 0

    count = 0
    conn = _get_conn()
    try:
        # interactions: prompt + response
        for row_id, prompt, response in conn.execute(
            "SELECT id, prompt, response FROM interactions WHERE user_id=?", (user_id,)
        ).fetchall():
            new_prompt = (
                _enc(user_id, prompt) if prompt and not prompt.startswith(_ENC_PREFIX) else prompt
            )
            new_resp = (
                _enc(user_id, response)
                if response and not response.startswith(_ENC_PREFIX)
                else response
            )
            if new_prompt != prompt or new_resp != response:
                conn.execute(
                    "UPDATE interactions SET prompt=?, response=? WHERE id=?",
                    (new_prompt, new_resp, row_id),
                )
                count += 1

        # agent_messages: query + response
        for row_id, query, response in conn.execute(
            "SELECT id, query, response FROM agent_messages WHERE user_id=?", (user_id,)
        ).fetchall():
            new_q = _enc(user_id, query) if query and not query.startswith(_ENC_PREFIX) else query
            new_r = (
                _enc(user_id, response)
                if response and not response.startswith(_ENC_PREFIX)
                else response
            )
            if new_q != query or new_r != response:
                conn.execute(
                    "UPDATE agent_messages SET query=?, response=? WHERE id=?",
                    (new_q, new_r, row_id),
                )
                count += 1

        # stm_daily_summary: summary
        for row_id, summary in conn.execute(
            "SELECT id, summary FROM stm_daily_summary WHERE user_id=?", (user_id,)
        ).fetchall():
            if summary and not summary.startswith(_ENC_PREFIX):
                conn.execute(
                    "UPDATE stm_daily_summary SET summary=? WHERE id=?",
                    (_enc(user_id, summary), row_id),
                )
                count += 1

        # verifications: user_text
        for row_id, user_text in conn.execute(
            "SELECT id, user_text FROM verifications WHERE user_id=?", (user_id,)
        ).fetchall():
            if user_text and not user_text.startswith(_ENC_PREFIX):
                conn.execute(
                    "UPDATE verifications SET user_text=? WHERE id=?",
                    (_enc(user_id, user_text), row_id),
                )
                count += 1

        # episodes: narrative + topics (written by nightjob but encrypted here for completeness)
        for row_id, narrative, topics in conn.execute(
            "SELECT id, narrative, topics FROM episodes WHERE user_id=?", (user_id,)
        ).fetchall():
            new_n = (
                _enc(user_id, narrative)
                if narrative and not narrative.startswith(_ENC_PREFIX)
                else narrative
            )
            new_t = (
                _enc(user_id, topics) if topics and not topics.startswith(_ENC_PREFIX) else topics
            )
            if new_n != narrative or new_t != topics:
                conn.execute(
                    "UPDATE episodes SET narrative=?, topics=? WHERE id=?", (new_n, new_t, row_id)
                )
                count += 1

        conn.commit()
        if count:
            logger.info("LTM migrate: encrypted %d rows for %s", count, user_id)
        return count
    except Exception as e:
        logger.warning("LTM migrate: failed for %s: %s", user_id, e)
        return 0
    finally:
        conn.close()
