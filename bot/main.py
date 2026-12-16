from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import ErrorEvent

from bot.config import get_settings
from bot.db.repository import Repository
from bot.db.session import create_engine_and_sessionmaker, init_db
from bot.db.storage import SQLAlchemyStorage
from bot.handlers import admin, checkout, customer
from bot.middlewares import DbSessionMiddleware

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger(__name__)


async def on_error(event: ErrorEvent) -> None:
    logger.exception("Unhandled error while processing update: %s", event.exception)
    update = event.update
    try:
        if update.callback_query:
            await update.callback_query.answer(
                "Что-то пошло не так. Попробуйте ещё раз.", show_alert=True
            )
        elif update.message:
            await update.message.answer(
                "⚠️ Что-то пошло не так. Попробуйте повторить действие или нажмите /start."
            )
    except Exception:
        pass


async def main() -> None:
    settings = get_settings()
    engine, session_factory = create_engine_and_sessionmaker(settings.database_url)
    await init_db(engine)

    async with session_factory() as session:
        await Repository(session).ensure_default_settings()

    # Persistent FSM storage (Redis if configured, otherwise SQLAlchemy DB storage)
    if settings.redis_url:
        from aiogram.fsm.storage.redis import RedisStorage

        storage = RedisStorage.from_url(settings.redis_url)
        logger.info("Using Redis FSM storage")
    else:
        storage = SQLAlchemyStorage(session_factory)
        logger.info("Using SQLAlchemy DB FSM storage")

    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher(storage=storage)

    dp.update.middleware(DbSessionMiddleware(session_factory, settings))
    dp.errors.register(on_error)

    dp.include_router(admin.router)
    dp.include_router(checkout.router)
    dp.include_router(customer.router)

    logger.info("Bot started (long polling). Admins: %s", settings.admin_ids)
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        await bot.session.close()
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
