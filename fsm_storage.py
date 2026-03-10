"""
Minimal SQLite-backed FSM storage for aiogram 3.
Survives bot restarts — state and data are persisted to a separate DB file.
"""
import asyncio
import json
import logging
from collections.abc import Mapping
from typing import Any

import aiosqlite
from aiogram.fsm.state import State
from aiogram.fsm.storage.base import BaseStorage, StorageKey

logger = logging.getLogger(__name__)


class SQLiteStorage(BaseStorage):
    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        self._db: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()

    async def _get_db(self) -> aiosqlite.Connection:
        async with self._lock:
            if self._db is None:
                self._db = await aiosqlite.connect(self._db_path)
                await self._db.execute("""
                    CREATE TABLE IF NOT EXISTS fsm (
                        key   TEXT PRIMARY KEY,
                        state TEXT,
                        data  TEXT NOT NULL DEFAULT '{}'
                    )
                """)
                await self._db.commit()
                logger.debug("SQLiteStorage: opened %s", self._db_path)
        return self._db

    @staticmethod
    def _key(key: StorageKey) -> str:
        return f"{key.bot_id}:{key.chat_id}:{key.user_id}:{key.destiny}"

    async def set_state(self, key: StorageKey, state: str | None = None) -> None:
        db = await self._get_db()
        k = self._key(key)
        # aiogram may pass a State object; convert to its string form for storage.
        if isinstance(state, State):
            state = state.state
        await db.execute(
            "INSERT INTO fsm (key, state) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET state = excluded.state",
            (k, state),
        )
        await db.commit()

    async def get_state(self, key: StorageKey) -> str | None:
        db = await self._get_db()
        cursor = await db.execute("SELECT state FROM fsm WHERE key = ?", (self._key(key),))
        row = await cursor.fetchone()
        return row[0] if row else None

    async def set_data(self, key: StorageKey, data: Mapping[str, Any]) -> None:
        db = await self._get_db()
        k = self._key(key)
        await db.execute(
            "INSERT INTO fsm (key, data) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET data = excluded.data",
            (k, json.dumps(data)),
        )
        await db.commit()

    async def get_data(self, key: StorageKey) -> dict[str, Any]:
        db = await self._get_db()
        cursor = await db.execute("SELECT data FROM fsm WHERE key = ?", (self._key(key),))
        row = await cursor.fetchone()
        return json.loads(row[0]) if row and row[0] else {}

    async def close(self) -> None:
        async with self._lock:
            if self._db is not None:
                await self._db.close()
                self._db = None
                logger.debug("SQLiteStorage: closed")
