from __future__ import annotations

from pathlib import Path
from typing import AsyncGenerator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from bot.db.models import Base


def create_engine_and_sessionmaker(
    database_url: str,
) -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    if database_url.startswith("sqlite"):
        # Ensure parent directory exists for SQLite file
        path_part = database_url.split("///", 1)[-1]
        if path_part and path_part != ":memory:":
            Path(path_part).parent.mkdir(parents=True, exist_ok=True)

    engine = create_async_engine(database_url, echo=False, future=True)
    session_factory = async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    return engine, session_factory


_MIGRATIONS = [
    ("products", "image_url", "VARCHAR(512)"),
    ("categories", "image_url", "VARCHAR(512)"),
    ("orders", "yookassa_payment_type", "VARCHAR(64)"),
    ("orders", "yookassa_fee", "INTEGER NOT NULL DEFAULT 0"),
    ("orders", "tax_amount", "INTEGER NOT NULL DEFAULT 0"),
    ("orders", "buyout_cost", "INTEGER NOT NULL DEFAULT 0"),
    ("orders", "delivery_expense", "INTEGER NOT NULL DEFAULT 0"),
    ("orders", "net_profit", "INTEGER NOT NULL DEFAULT 0"),
]


async def init_db(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        for table, column, col_type in _MIGRATIONS:
            try:
                await conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {col_type}"))
            except Exception:
                pass


async def get_session(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncGenerator[AsyncSession, None]:
    async with session_factory() as session:
        yield session
