import os
import logging
import aiosqlite

logger = logging.getLogger(__name__)

DB_NAME = os.path.join(os.path.dirname(os.path.abspath(__file__)), "voting_bot.db")

MAX_NAME_LENGTH = 100

_db = None

async def get_db():
    global _db
    if _db is None:
        logger.info("Opening SQLite DB: %s", DB_NAME)
        _db = await aiosqlite.connect(DB_NAME)
    return _db

async def close_db():
    global _db
    if _db is not None:
        logger.info("Closing SQLite DB")
        await _db.close()
        _db = None

async def init_db():
    logger.info("Initializing DB schema (if needed)")
    db = await get_db()
    await db.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            full_name TEXT,
            role TEXT
        )
    """)
    await db.execute("""
        CREATE TABLE IF NOT EXISTS sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            candidate_name TEXT,
            is_active INTEGER DEFAULT 1
        )
    """)
    await db.execute("""
        CREATE TABLE IF NOT EXISTS votes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id INTEGER,
            user_id INTEGER,
            choice TEXT,
            FOREIGN KEY (user_id) REFERENCES users (user_id)
        )
    """)
    # Prevent double votes at the DB level (safety net for race conditions)
    await db.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_votes_session_user
        ON votes (session_id, user_id)
    """)
    await db.execute("""
        CREATE TABLE IF NOT EXISTS invites (
            token TEXT PRIMARY KEY,
            role TEXT NOT NULL,
            created_by INTEGER NOT NULL,
            used_by INTEGER
        )
    """)
    await db.commit()

async def close_stale_sessions():
    """Close any sessions left active from a previous bot run."""
    db = await get_db()
    cursor = await db.execute("SELECT COUNT(*) FROM sessions WHERE is_active = 1")
    count = (await cursor.fetchone())[0]
    if count > 0:
        await db.execute("UPDATE sessions SET is_active = 0 WHERE is_active = 1")
        await db.commit()
        logger.info(f"{count} ta eskirgan sessiya yopildi.")

async def get_user_role(user_id):
    db = await get_db()
    cursor = await db.execute("SELECT role FROM users WHERE user_id = ?", (user_id,))
    row = await cursor.fetchone()
    return row[0] if row else None

async def add_user(user_id, full_name, role):
    db = await get_db()
    await db.execute("INSERT OR REPLACE INTO users (user_id, full_name, role) VALUES (?, ?, ?)",
                     (user_id, full_name, role))
    await db.commit()

async def remove_user(user_id):
    db = await get_db()
    await db.execute("DELETE FROM users WHERE user_id = ?", (user_id,))
    await db.commit()

async def update_user_name(user_id, new_name):
    db = await get_db()
    await db.execute("UPDATE users SET full_name = ? WHERE user_id = ?", (new_name, user_id))
    await db.commit()

async def save_vote(session_id, user_id, choice):
    db = await get_db()
    await db.execute("INSERT INTO votes (session_id, user_id, choice) VALUES (?, ?, ?)",
                     (session_id, user_id, choice))
    await db.commit()

async def get_admin_dashboard_status():
    """
    Returns a dictionary with:
    - jury_count: int
    - has_chairman: bool
    - active_session: bool
    """
    db = await get_db()
    cursor = await db.execute("SELECT COUNT(*) FROM users WHERE role IN ('jury', 'chairman')")
    jury_count = (await cursor.fetchone())[0]

    cursor = await db.execute("SELECT 1 FROM users WHERE role = 'chairman'")
    has_chairman = True if await cursor.fetchone() else False

    cursor = await db.execute("SELECT 1 FROM sessions WHERE is_active = 1")
    active_session = True if await cursor.fetchone() else False

    return {
        "jury_count": jury_count,
        "has_chairman": has_chairman,
        "active_session": active_session
    }

async def create_invite(token, role, created_by):
    db = await get_db()
    await db.execute(
        "INSERT INTO invites (token, role, created_by) VALUES (?, ?, ?)",
        (token, role, created_by)
    )
    await db.commit()

async def validate_invite(token):
    db = await get_db()
    cursor = await db.execute(
        "SELECT role FROM invites WHERE token = ? AND used_by IS NULL", (token,)
    )
    row = await cursor.fetchone()
    return row[0] if row else None

async def claim_invite(token, user_id):
    db = await get_db()
    cursor = await db.execute(
        "UPDATE invites SET used_by = ? WHERE token = ? AND used_by IS NULL",
        (user_id, token)
    )
    await db.commit()
    if cursor.rowcount == 0:
        return None
    cursor = await db.execute("SELECT role FROM invites WHERE token = ?", (token,))
    row = await cursor.fetchone()
    return row[0] if row else None
