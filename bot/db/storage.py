from __future__ import annotations

import json
from typing import Any, Dict, Optional

from aiogram.fsm.state import State
from aiogram.fsm.storage.base import BaseStorage, StateType, StorageKey
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from bot.db.models import FSMStateRecord


class SQLAlchemyStorage(BaseStorage):
    """Persistent FSM storage backed by SQLAlchemy (SQLite or PostgreSQL)."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    @staticmethod
    def _make_key(key: StorageKey) -> str:
        return f"{key.bot_id}:{key.chat_id}:{key.user_id}:{key.thread_id or ''}:{key.destiny}"

    async def set_state(self, key: StorageKey, state: StateType = None) -> None:
        raw_key = self._make_key(key)
        state_str = state.state if isinstance(state, State) else state
        async with self._session_factory() as session:
            rec = await session.get(FSMStateRecord, raw_key)
            if rec is None:
                rec = FSMStateRecord(key=raw_key, state=state_str, data="{}")
                session.add(rec)
            else:
                rec.state = state_str
            await session.commit()

    async def get_state(self, key: StorageKey) -> Optional[str]:
        raw_key = self._make_key(key)
        async with self._session_factory() as session:
            result = await session.execute(
                select(FSMStateRecord.state).where(FSMStateRecord.key == raw_key)
            )
            return result.scalar_one_or_none()

    async def set_data(self, key: StorageKey, data: Dict[str, Any]) -> None:
        raw_key = self._make_key(key)
        serialized = json.dumps(data, ensure_ascii=False, default=str)
        async with self._session_factory() as session:
            rec = await session.get(FSMStateRecord, raw_key)
            if rec is None:
                rec = FSMStateRecord(key=raw_key, state=None, data=serialized)
                session.add(rec)
            else:
                rec.data = serialized
            await session.commit()

    async def get_data(self, key: StorageKey) -> Dict[str, Any]:
        raw_key = self._make_key(key)
        async with self._session_factory() as session:
            result = await session.execute(
                select(FSMStateRecord.data).where(FSMStateRecord.key == raw_key)
            )
            raw = result.scalar_one_or_none()
            if not raw:
                return {}
            try:
                parsed = json.loads(raw)
                return parsed if isinstance(parsed, dict) else {}
            except json.JSONDecodeError:
                return {}

    async def close(self) -> None:
        pass
