from __future__ import annotations

from pathlib import Path
from typing import AsyncGenerator

from sqlalchemy import event, inspect, text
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
    is_sqlite = database_url.startswith("sqlite")
    if is_sqlite:
        # Ensure parent directory exists for SQLite file
        path_part = database_url.split("///", 1)[-1]
        if path_part and path_part != ":memory:":
            Path(path_part).parent.mkdir(parents=True, exist_ok=True)

    engine = create_async_engine(database_url, echo=False, future=True)

    if is_sqlite:

        @event.listens_for(engine.sync_engine, "connect")
        def _set_sqlite_pragma(dbapi_connection, _connection_record) -> None:  # type: ignore[no-untyped-def]
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.execute("PRAGMA busy_timeout=5000")
            finally:
                cursor.close()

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
    ("orders", "bonus_used", "INTEGER NOT NULL DEFAULT 0"),
    ("orders", "referral_reward", "INTEGER NOT NULL DEFAULT 0"),
    ("orders", "referral_percent_applied", "FLOAT"),
    ("users", "referral_code", "VARCHAR(32)"),
    ("users", "referred_by_id", "INTEGER"),
    ("users", "referred_at", "TIMESTAMP"),
    ("users", "referral_balance", "INTEGER NOT NULL DEFAULT 0"),
    ("users", "referral_total_earned", "INTEGER NOT NULL DEFAULT 0"),
    ("users", "custom_referral_percent", "FLOAT"),
]

_POST_MIGRATION_INDEXES = [
    "CREATE UNIQUE INDEX IF NOT EXISTS ix_users_referral_code ON users (referral_code)",
    "CREATE INDEX IF NOT EXISTS ix_users_referred_by_id ON users (referred_by_id)",
]


async def init_db(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

        def _existing_columns(sync_conn) -> dict[str, set[str]]:  # type: ignore[no-untyped-def]
            insp = inspect(sync_conn)
            out: dict[str, set[str]] = {}
            for table in {t for t, _, _ in _MIGRATIONS}:
                if insp.has_table(table):
                    out[table] = {col["name"] for col in insp.get_columns(table)}
            return out

        existing = await conn.run_sync(_existing_columns)
        for table, column, col_type in _MIGRATIONS:
            if table in existing and column not in existing[table]:
                await conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {col_type}"))
                existing[table].add(column)

        for idx_sql in _POST_MIGRATION_INDEXES:
            await conn.execute(text(idx_sql))


async def get_session(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncGenerator[AsyncSession, None]:
    async with session_factory() as session:
        yield session
