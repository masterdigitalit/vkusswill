from __future__ import annotations

import html
from typing import Optional

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from bot.db.models import (
    DELIVERY_TYPE_LABELS,
    ORDER_STATUS_LABELS,
    PAYMENT_METHOD_LABELS,
    PAYMENT_STATUS_LABELS,
    Order,
    Product,
)


def fmt_price(kopecks: int) -> str:
    """Format kopecks integer into readable RUB string."""
    sign = "−" if kopecks < 0 else ""
    abs_k = abs(kopecks)
    rub = abs_k / 100
    if abs_k % 100 == 0:
        return f"{sign}{int(rub):,} ₽".replace(",", " ")
    return f"{sign}{rub:,.2f} ₽".replace(",", " ")


def fmt_percent(value: float) -> str:
    """Format percentage nicely without trailing .0 (e.g. 5%, 7.5%)."""
    rounded = round(float(value), 2)
    if rounded == int(rounded):
        return f"{int(rounded)}%"
    return f"{rounded:g}%"


def parse_price_to_kopecks(text: str) -> Optional[int]:
    """Parse user-entered price (e.g. '199', '199.50', '199,5') into kopecks."""
    cleaned = text.strip().replace(" ", "").replace("₽", "").replace(",", ".")
    try:
        val = float(cleaned)
    except ValueError:
        return None
    if val < 0:
        return None
    return int(round(val * 100))


def escape(text: Optional[str]) -> str:
    return html.escape(text or "")


def render_product_card(product: Product, cart_qty: int = 0) -> str:
    lines = [f"<b>{escape(product.name)}</b>"]
    if product.weight:
        lines.append(f"⚖️ Вес/объём: {escape(product.weight)}")
    lines.append(
        f"💰 Цена: <s>{fmt_price(product.vv_price)}</s> → <b>{fmt_price(product.our_price)}</b>"
    )
    if product.description:
        lines.append(f"\n{escape(product.description)}")
    if cart_qty > 0:
        lines.append(f"\n🛒 В корзине: <b>{cart_qty} шт.</b> ({fmt_price(product.our_price * cart_qty)})")
    return "\n".join(lines)


def render_order_card(order: Order, *, for_admin: bool = False) -> str:
    status_label = ORDER_STATUS_LABELS.get(order.status, order.status)
    delivery_label = DELIVERY_TYPE_LABELS.get(order.delivery_type, order.delivery_type)
    pay_method = PAYMENT_METHOD_LABELS.get(order.payment_method, order.payment_method)
    pay_status = PAYMENT_STATUS_LABELS.get(order.payment_status, order.payment_status)

    lines = [
        f"📦 <b>Заказ №{escape(order.number)}</b>",
        f"Статус: <b>{status_label}</b>",
    ]
    if for_admin:
        username = f" (@{escape(order.user.username)})" if order.user and order.user.username else ""
        lines.append(f"👤 Клиент: {escape(order.customer_name)}{username}")
        lines.append(f"📞 Телефон: <code>{escape(order.customer_phone)}</code>")
        if order.admin_id:
            lines.append(f"🧑‍💼 Ответственный админ ID: <code>{order.admin_id}</code>")

    lines.append(f"\n{delivery_label}")
    lines.append(f"📍 {escape(order.address_or_metro)}")
    lines.append(f"🕒 Удобное время: {escape(order.preferred_time)}")
    if order.comment:
        lines.append(f"💬 Комментарий: {escape(order.comment)}")

    lines.append("\n<b>Состав заказа:</b>")
    for item in order.items:
        subtotal = fmt_price(item.price * item.quantity)
        if item.out_of_stock:
            lines.append(
                f"• <s>{escape(item.product_name)} × {item.quantity} ({subtotal})</s> — <i>нет в наличии</i>"
            )
        else:
            lines.append(f"• {escape(item.product_name)} × {item.quantity} — {subtotal}")

    lines.append(f"\nТовары: {fmt_price(order.items_total)}")
    if getattr(order, "bonus_used", 0) > 0:
        lines.append(f"🎁 Списано бонусов: −{fmt_price(order.bonus_used)}")
    lines.append(f"Доставка: {fmt_price(order.delivery_cost)}")
    lines.append(f"<b>Итого: {fmt_price(order.total_amount)}</b>")
    if for_admin and getattr(order, "referral_reward", 0) > 0:
        pct_str = (
            f" ({fmt_percent(order.referral_percent_applied)})"
            if order.referral_percent_applied is not None
            else ""
        )
        lines.append(f"🤝 Реф. начисление рефереру: {fmt_price(order.referral_reward)}{pct_str}")
    lines.append(f"\nОплата: {pay_method} ({pay_status})")
    if order.cancel_reason:
        lines.append(f"❗ Причина отмены: {escape(order.cancel_reason)}")
    return "\n".join(lines)


async def edit_or_send(
    target: CallbackQuery | Message,
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
) -> Message:
    """Edit existing text message to keep chat clean, or send a new one if photo/uneditable."""
    if isinstance(target, CallbackQuery):
        msg = target.message
        if isinstance(msg, Message):
            if msg.photo:
                try:
                    await msg.delete()
                except TelegramBadRequest:
                    pass
                return await msg.answer(text, reply_markup=reply_markup)
            try:
                edited = await msg.edit_text(text, reply_markup=reply_markup)
                if isinstance(edited, Message):
                    return edited
                return msg
            except TelegramBadRequest as exc:
                if "message is not modified" in str(exc).lower():
                    return msg
                return await msg.answer(text, reply_markup=reply_markup)
        raise RuntimeError("CallbackQuery has no accessible message")
    return await target.answer(text, reply_markup=reply_markup)
