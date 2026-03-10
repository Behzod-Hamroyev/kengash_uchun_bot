import os
import time
import logging
import aiosqlite

logger = logging.getLogger(__name__)

DB_NAME = os.path.join(os.path.dirname(os.path.abspath(__file__)), "voting_bot.db")

MAX_NAME_LENGTH = 100

# How long a freshly generated invite link stays valid (env-configurable).
INVITE_EXPIRY_HOURS: int = int(os.getenv("INVITE_EXPIRY_HOURS", "48"))

_db: aiosqlite.Connection | None = None


async def get_db() -> aiosqlite.Connection:
    global _db
    if _db is None:
        logger.info("Opening SQLite DB: %s", DB_NAME)
        _db = await aiosqlite.connect(DB_NAME)
    return _db


async def close_db() -> None:
    global _db
    if _db is not None:
        logger.info("Closing SQLite DB")
        await _db.close()
        _db = None


async def init_db() -> None:
    logger.info("Initializing DB schema (if needed)")
    db = await get_db()
    await db.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id   INTEGER PRIMARY KEY,
            full_name TEXT,
            role      TEXT
        )
    """)
    await db.execute("""
        CREATE TABLE IF NOT EXISTS sessions (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            candidate_name   TEXT,
            is_active        INTEGER DEFAULT 1,
            started_at       INTEGER,
            duration_seconds INTEGER
        )
    """)
    await db.execute("""
        CREATE TABLE IF NOT EXISTS votes (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id INTEGER,
            user_id    INTEGER,
            choice     TEXT,
            FOREIGN KEY (user_id) REFERENCES users (user_id)
        )
    """)
    # Prevent double-votes at the DB level (race-condition safety net).
    await db.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_votes_session_user
        ON votes (session_id, user_id)
    """)
    await db.execute("""
        CREATE TABLE IF NOT EXISTS invites (
            token      TEXT    PRIMARY KEY,
            role       TEXT    NOT NULL,
            created_by INTEGER NOT NULL,
            used_by    INTEGER,
            expires_at INTEGER
        )
    """)
    await db.execute("""
        CREATE TABLE IF NOT EXISTS session_exclusions (
            session_id INTEGER NOT NULL,
            user_id    INTEGER NOT NULL,
            PRIMARY KEY (session_id, user_id)
        )
    """)
    await db.execute("""
        CREATE TABLE IF NOT EXISTS session_members (
            session_id INTEGER NOT NULL,
            user_id    INTEGER NOT NULL,
            full_name  TEXT    NOT NULL,
            role       TEXT    NOT NULL,
            PRIMARY KEY (session_id, user_id)
        )
    """)
    await _run_migrations(db)
    await db.commit()


async def _run_migrations(db: aiosqlite.Connection) -> None:
    """Safe additive migrations — idempotent, run on every startup."""
    cursor = await db.execute("PRAGMA table_info(invites)")
    cols = {row[1] for row in await cursor.fetchall()}
    if "expires_at" not in cols:
        await db.execute("ALTER TABLE invites ADD COLUMN expires_at INTEGER")
        logger.info("Migration: added invites.expires_at")

    cursor = await db.execute("PRAGMA table_info(sessions)")
    cols = {row[1] for row in await cursor.fetchall()}
    if "started_at" not in cols:
        await db.execute("ALTER TABLE sessions ADD COLUMN started_at INTEGER")
        logger.info("Migration: added sessions.started_at")
    if "duration_seconds" not in cols:
        await db.execute("ALTER TABLE sessions ADD COLUMN duration_seconds INTEGER")
        logger.info("Migration: added sessions.duration_seconds")
    if "chairman_id" not in cols:
        await db.execute("ALTER TABLE sessions ADD COLUMN chairman_id INTEGER")
        logger.info("Migration: added sessions.chairman_id")
    if "ended_at" not in cols:
        await db.execute("ALTER TABLE sessions ADD COLUMN ended_at INTEGER")
        logger.info("Migration: added sessions.ended_at")


async def close_stale_sessions() -> None:
    """Close sessions left open from a previous crash/restart."""
    db = await get_db()
    cursor = await db.execute("SELECT COUNT(*) FROM sessions WHERE is_active = 1")
    count = (await cursor.fetchone())[0]
    if count > 0:
        await db.execute("UPDATE sessions SET is_active = 0 WHERE is_active = 1")
        await db.commit()
        logger.info("%d stale session(s) closed on startup.", count)


async def cleanup_expired_invites() -> None:
    """Delete unused invite tokens whose expiry has passed."""
    db = await get_db()
    now = int(time.time())
    cursor = await db.execute(
        "DELETE FROM invites WHERE used_by IS NULL "
        "AND expires_at IS NOT NULL AND expires_at < ?",
        (now,),
    )
    await db.commit()
    if cursor.rowcount:
        logger.info("Cleaned up %d expired invite(s).", cursor.rowcount)


# ── User helpers ───────────────────────────────────────────────────────────────

async def get_user_role(user_id: int) -> str | None:
    db = await get_db()
    cursor = await db.execute("SELECT role FROM users WHERE user_id = ?", (user_id,))
    row = await cursor.fetchone()
    return row[0] if row else None


async def add_user(user_id: int, full_name: str, role: str) -> None:
    db = await get_db()
    await db.execute(
        "INSERT OR REPLACE INTO users (user_id, full_name, role) VALUES (?, ?, ?)",
        (user_id, full_name, role),
    )
    await db.commit()


async def remove_user(user_id: int) -> None:
    db = await get_db()
    await db.execute("DELETE FROM users WHERE user_id = ?", (user_id,))
    await db.commit()


async def update_user_name(user_id: int, new_name: str) -> None:
    db = await get_db()
    await db.execute(
        "UPDATE users SET full_name = ? WHERE user_id = ?", (new_name, user_id)
    )
    await db.commit()


# ── Vote helpers ───────────────────────────────────────────────────────────────

async def save_vote(session_id: int, user_id: int, choice: str) -> None:
    """Insert a vote row. Raises aiosqlite.IntegrityError on duplicate (UNIQUE constraint)."""
    db = await get_db()
    await db.execute(
        "INSERT INTO votes (session_id, user_id, choice) VALUES (?, ?, ?)",
        (session_id, user_id, choice),
    )
    await db.commit()


# ── Admin dashboard ────────────────────────────────────────────────────────────

async def get_admin_dashboard_status() -> dict:
    db = await get_db()
    cursor = await db.execute(
        "SELECT COUNT(*) FROM users WHERE role IN ('jury', 'chairman')"
    )
    jury_count = (await cursor.fetchone())[0]

    cursor = await db.execute("SELECT 1 FROM users WHERE role = 'chairman'")
    has_chairman = bool(await cursor.fetchone())

    cursor = await db.execute("SELECT 1 FROM sessions WHERE is_active = 1")
    active_session = bool(await cursor.fetchone())

    return {
        "jury_count": jury_count,
        "has_chairman": has_chairman,
        "active_session": active_session,
    }


# ── Invite helpers ─────────────────────────────────────────────────────────────

async def create_invite(token: str, role: str, created_by: int) -> None:
    db = await get_db()
    expires_at = int(time.time()) + INVITE_EXPIRY_HOURS * 3600
    await db.execute(
        "INSERT INTO invites (token, role, created_by, expires_at) VALUES (?, ?, ?, ?)",
        (token, role, created_by, expires_at),
    )
    await db.commit()


async def validate_invite(token: str) -> str | None:
    """Return role if token is valid and unexpired; else None."""
    db = await get_db()
    now = int(time.time())
    cursor = await db.execute(
        "SELECT role FROM invites "
        "WHERE token = ? AND used_by IS NULL "
        "AND (expires_at IS NULL OR expires_at > ?)",
        (token, now),
    )
    row = await cursor.fetchone()
    return row[0] if row else None


async def claim_invite(token: str, user_id: int) -> str | None:
    """Atomically mark an invite as used. Returns the role or None if already claimed/expired."""
    db = await get_db()
    now = int(time.time())
    cursor = await db.execute(
        "UPDATE invites SET used_by = ? "
        "WHERE token = ? AND used_by IS NULL "
        "AND (expires_at IS NULL OR expires_at > ?)",
        (user_id, token, now),
    )
    await db.commit()
    if cursor.rowcount == 0:
        return None
    cursor = await db.execute("SELECT role FROM invites WHERE token = ?", (token,))
    row = await cursor.fetchone()
    return row[0] if row else None


async def add_session_exclusions(session_id: int, user_ids: list[int]) -> None:
    """Record which members are excluded from a specific session."""
    if not user_ids:
        return
    db = await get_db()
    await db.executemany(
        "INSERT OR IGNORE INTO session_exclusions (session_id, user_id) VALUES (?, ?)",
        [(session_id, uid) for uid in user_ids],
    )
    await db.commit()


# ── Session helpers ────────────────────────────────────────────────────────────

async def get_session_time_remaining(s_id: int) -> int | None:
    """Seconds remaining for an active session. Returns None if data is unavailable."""
    db = await get_db()
    cursor = await db.execute(
        "SELECT started_at, duration_seconds FROM sessions WHERE id = ? AND is_active = 1",
        (s_id,),
    )
    row = await cursor.fetchone()
    if not row or row[0] is None or row[1] is None:
        return None
    remaining = row[1] - (int(time.time()) - row[0])
    return max(0, remaining)


async def get_session_history(limit: int = 5) -> list[dict]:
    """Returns the last *limit* completed sessions with aggregate vote counts."""
    db = await get_db()
    cursor = await db.execute(
        "SELECT id, candidate_name FROM sessions "
        "WHERE is_active = 0 ORDER BY id DESC LIMIT ?",
        (limit,),
    )
    sessions = await cursor.fetchall()
    result = []
    for s_id, c_name in sessions:
        cursor = await db.execute(
            "SELECT choice, COUNT(*) FROM votes WHERE session_id = ? GROUP BY choice",
            (s_id,),
        )
        counts = dict(await cursor.fetchall())
        result.append({
            "id": s_id,
            "candidate_name": c_name,
            "yes": counts.get("yes", 0),
            "no": counts.get("no", 0),
        })
    return result


async def get_all_past_sessions() -> list[dict]:
    """All completed sessions ordered by most recent first."""
    db = await get_db()
    cursor = await db.execute(
        "SELECT id, candidate_name, started_at FROM sessions "
        "WHERE is_active = 0 ORDER BY id DESC"
    )
    rows = await cursor.fetchall()
    return [{"id": r[0], "candidate_name": r[1], "started_at": r[2]} for r in rows]


async def get_session_archive_detail(s_id: int) -> dict | None:
    """Full archive data for a completed session."""
    db = await get_db()
    cursor = await db.execute(
        "SELECT candidate_name, started_at, ended_at, chairman_id "
        "FROM sessions WHERE id = ? AND is_active = 0",
        (s_id,),
    )
    row = await cursor.fetchone()
    if not row:
        return None
    c_name, started_at, ended_at, chairman_id = row

    # Get members from snapshot table (populated since this feature was added).
    cursor = await db.execute(
        "SELECT user_id, full_name, role FROM session_members WHERE session_id = ?",
        (s_id,),
    )
    member_rows = await cursor.fetchall()

    if member_rows:
        # Snapshot exists — use it for accurate historical names.
        member_map = {uid: (name, role) for uid, name, role in member_rows}
        cursor = await db.execute(
            "SELECT user_id, choice FROM votes WHERE session_id = ?", (s_id,)
        )
        vote_map = {uid: choice for uid, choice in await cursor.fetchall()}
        members = [(name, role, vote_map.get(uid)) for uid, (name, role) in member_map.items()]
        # Chairman name from snapshot
        chair_entry = next((name for uid, (name, role) in member_map.items() if role == "chairman"), None)
        if not chair_entry and chairman_id:
            cursor = await db.execute("SELECT full_name FROM users WHERE user_id = ?", (chairman_id,))
            r = await cursor.fetchone()
            chair_entry = r[0] if r else "Noma'lum"
        chairman_name = chair_entry or "Noma'lum"
    else:
        # Legacy session — fall back to current users table.
        cursor = await db.execute(
            """SELECT u.full_name, u.role, v.choice FROM users u
               LEFT JOIN votes v ON u.user_id = v.user_id AND v.session_id = ?
               WHERE u.role IN ('jury', 'chairman')""",
            (s_id,),
        )
        members = await cursor.fetchall()
        if chairman_id:
            cursor = await db.execute("SELECT full_name FROM users WHERE user_id = ?", (chairman_id,))
            r = await cursor.fetchone()
            chairman_name = r[0] if r else "Noma'lum"
        else:
            chairman_name = next((name for name, role, _ in members if role == "chairman"), "Noma'lum")

    yes_names     = [name for name, role, choice in members if choice == "yes"]
    no_names      = [name for name, role, choice in members if choice == "no"]
    not_voted_names = [name for name, role, choice in members if choice is None]

    total = len(members)
    yes   = len(yes_names)
    no    = len(no_names)

    return {
        "candidate_name":   c_name,
        "started_at":       started_at,
        "ended_at":         ended_at,
        "chairman_name":    chairman_name,
        "total":            total,
        "yes":              yes,
        "no":               no,
        "voted":            yes + no,
        "yes_names":        yes_names,
        "no_names":         no_names,
        "not_voted_names":  not_voted_names,
    }


async def add_session_members(session_id: int, members: list[tuple[int, str, str]]) -> None:
    """Snapshot participating members (user_id, full_name, role) at session start."""
    if not members:
        return
    db = await get_db()
    await db.executemany(
        "INSERT OR IGNORE INTO session_members (session_id, user_id, full_name, role) "
        "VALUES (?, ?, ?, ?)",
        [(session_id, uid, name, role) for uid, name, role in members],
    )
    await db.commit()
