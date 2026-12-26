from __future__ import annotations

import logging
from typing import Optional

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

from bot.config import Settings
from bot.db.models import Order, OrderStatus, PaymentMethod
from bot.db.repository import Repository
from bot.utils.formatting import escape, fmt_percent, fmt_price, render_order_card

logger = logging.getLogger(__name__)


def _new_order_admin_kb(order: Order, webapp_url: str = "") -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="✋ Взять в работу", callback_data=f"adm_ord_take:{order.id}")],
    ]
    if webapp_url:
        sep = "&" if "?" in webapp_url else "?"
        rows.append(
            [
                InlineKeyboardButton(
                    text="🚀 Открыть заказ в Mini App",
                    web_app=WebAppInfo(url=f"{webapp_url}{sep}admin=1&order={order.id}"),
                )
            ]
        )
    rows.append(
        [InlineKeyboardButton(text="📋 Открыть в боте", callback_data=f"adm_ord:{order.id}")]
    )
    if order.user and order.user.username:
        rows.append(
            [
                InlineKeyboardButton(
                    text="💬 Написать клиенту",
                    url=f"https://t.me/{order.user.username}",
                )
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def notify_admins_new_order(
    bot: Bot, repo: Repository, settings: Settings, order: Order
) -> None:
    text = f"🔔 <b>Новый заказ!</b>\n\n{render_order_card(order, for_admin=True)}"
    kb = _new_order_admin_kb(order, webapp_url=settings.webapp_url)
    for admin_id in settings.admin_ids:
        try:
            sent = await bot.send_message(admin_id, text, reply_markup=kb)
            await repo.save_admin_order_message(order.id, admin_id, sent.message_id)
        except Exception as exc:
            logger.warning("Failed to notify admin %s about order %s: %s", admin_id, order.number, exc)


async def update_admin_messages_order_taken(
    bot: Bot, order: Order, taken_by_name: str
) -> None:
    """Update notification cards for all admins when someone takes the order."""
    text = (
        f"👨‍🍳 <b>Заказ взят в работу ({escape(taken_by_name)})</b>\n\n"
        f"{render_order_card(order, for_admin=True)}"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📋 Открыть карточку заказа", callback_data=f"adm_ord:{order.id}")]
        ]
    )
    for rec in order.admin_messages:
        try:
            await bot.edit_message_text(
                chat_id=rec.admin_telegram_id,
                message_id=rec.message_id,
                text=text,
                reply_markup=kb,
            )
        except TelegramBadRequest:
            pass
        except Exception as exc:
            logger.warning("Failed to update admin message %s: %s", rec.admin_telegram_id, exc)


async def notify_customer_status_change(
    bot: Bot, order: Order, new_status: str, extra_note: Optional[str] = None
) -> None:
    if not order.user:
        return

    num = escape(order.number)
    if new_status == OrderStatus.ACCEPTED:
        text = f"👨‍🍳 <b>Заказ №{num} в работе</b>, собираем продукты."
    elif new_status == OrderStatus.PURCHASED:
        missing = [i for i in order.items if i.out_of_stock]
        lines = [f"🛍 <b>Продукты по заказу №{num} куплены!</b>"]
        if missing:
            lines.append("\nК сожалению, в магазине не оказалось:")
            for m in missing:
                lines.append(f"• {escape(m.product_name)} × {m.quantity}")
            lines.append(f"\nНовая итоговая сумма: <b>{fmt_price(order.total_amount)}</b>")
            if order.payment_method == PaymentMethod.ONLINE:
                lines.append("Разница будет возвращена на вашу карту через ЮKassa.")
        text = "\n".join(lines)
    elif new_status == OrderStatus.IN_DELIVERY:
        text = (
            f"🚚 <b>Заказ №{num} в пути!</b>\n"
            f"📍 Место: {escape(order.address_or_metro)}\n"
            f"🕒 Время: {escape(order.preferred_time)}"
        )
    elif new_status == OrderStatus.COMPLETED:
        text = f"✅ <b>Заказ №{num} выполнен.</b> Спасибо за заказ!"
    elif new_status == OrderStatus.CANCELLED:
        reason = escape(order.cancel_reason or "Не указана")
        lines = [f"❌ <b>Заказ №{num} отменён.</b>", f"Причина: {reason}"]
        if order.payment_method == PaymentMethod.ONLINE:
            lines.append("Возврат средств будет оформлен через ЮKassa в ближайшее время.")
        text = "\n".join(lines)
    else:
        return

    if extra_note:
        text += f"\n\n{extra_note}"

    try:
        await bot.send_message(order.user.telegram_id, text)
    except Exception as exc:
        logger.warning("Failed to notify customer %s: %s", order.user.telegram_id, exc)


async def notify_referrer_new_referral(
    bot: Bot,
    referrer_telegram_id: int,
    invited_name: str,
    effective_percent: float,
) -> None:
    try:
        await bot.send_message(
            referrer_telegram_id,
            f"🤝 <b>По вашей реферальной ссылке присоединился {escape(invited_name)}!</b>\n"
            f"Вы будете получать <b>{fmt_percent(effective_percent)}</b> бонусами с его выполненных заказов.",
        )
    except Exception as exc:
        logger.warning("Failed to notify referrer %s about new referral: %s", referrer_telegram_id, exc)


async def notify_referrer_reward(
    bot: Bot,
    reward_event: Optional[dict[str, object]],
) -> None:
    if not reward_event:
        return
    try:
        tg_id = int(reward_event["referrer_telegram_id"])  # type: ignore[arg-type]
        order_number = str(reward_event["order_number"])
        reward = int(reward_event["reward"])  # type: ignore[arg-type]
        percent = float(reward_event["percent"])  # type: ignore[arg-type]
        new_balance = int(reward_event["new_balance"])  # type: ignore[arg-type]
        await bot.send_message(
            tg_id,
            f"🎁 <b>Реферальный бонус начислен!</b>\n\n"
            f"Выполнен заказ приглашённого друга (№{escape(order_number)}).\n"
            f"Начислено: <b>+{fmt_price(reward)}</b> ({fmt_percent(percent)})\n"
            f"Текущий бонусный баланс: <b>{fmt_price(new_balance)}</b>",
        )
    except Exception as exc:
        logger.warning("Failed to notify referrer about reward: %s", exc)
