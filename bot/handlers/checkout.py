from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    LabeledPrice,
    Message,
    PreCheckoutQuery,
    ReplyKeyboardRemove,
)

from bot.config import Settings
from bot.db.models import (
    DELIVERY_TYPE_LABELS,
    PAYMENT_METHOD_LABELS,
    DeliveryType,
    PaymentMethod,
    PaymentStatus,
)
from bot.db.repository import Repository
from bot.keyboards.customer import (
    back_home_kb,
    checkout_back_kb,
    checkout_comment_kb,
    checkout_confirm_kb,
    checkout_delivery_kb,
    checkout_metro_kb,
    checkout_payment_kb,
    share_contact_reply_kb,
)
from bot.services.notifications import notify_admins_new_order
from bot.states import CheckoutState
from bot.utils.formatting import edit_or_send, escape, fmt_price

logger = logging.getLogger(__name__)
router = Router(name="checkout")

# Per-user lock to prevent double-click on "Подтвердить заказ"
_CONFIRM_LOCKS: dict[int, asyncio.Lock] = {}


def _get_lock(user_id: int) -> asyncio.Lock:
    lock = _CONFIRM_LOCKS.get(user_id)
    if lock is None:
        lock = asyncio.Lock()
        _CONFIRM_LOCKS[user_id] = lock
    return lock


async def _ask_name(target: CallbackQuery | Message, state: FSMContext) -> None:
    await state.set_state(CheckoutState.name)
    await edit_or_send(
        target,
        "📝 <b>Оформление заказа (шаг 1/7)</b>\n\nКак к вам обращаться? Введите ваше имя:",
        reply_markup=checkout_back_kb("name"),
    )


async def _ask_phone(target: CallbackQuery | Message, state: FSMContext) -> None:
    await state.set_state(CheckoutState.phone)
    text = (
        "📱 <b>Оформление заказа (шаг 2/7)</b>\n\n"
        "Отправьте ваш номер телефона кнопкой ниже или введите вручную (например, +79991234567):"
    )
    if isinstance(target, CallbackQuery) and isinstance(target.message, Message):
        await target.message.answer(text, reply_markup=share_contact_reply_kb())
        await target.message.answer("Навигация:", reply_markup=checkout_back_kb("phone"))
    elif isinstance(target, Message):
        await target.answer(text, reply_markup=share_contact_reply_kb())
        await target.answer("Навигация:", reply_markup=checkout_back_kb("phone"))


async def _ask_delivery_type(
    target: CallbackQuery | Message, state: FSMContext, repo: Repository
) -> None:
    await state.set_state(CheckoutState.delivery_type)
    delivery_cost = await repo.get_delivery_cost()
    await edit_or_send(
        target,
        "🚚 <b>Оформление заказа (шаг 3/7)</b>\n\n"
        "Выберите способ получения (работаем по Москве):",
        reply_markup=checkout_delivery_kb(delivery_cost),
    )


async def _ask_address_or_metro(target: CallbackQuery | Message, state: FSMContext) -> None:
    await state.set_state(CheckoutState.address_or_metro)
    data = await state.get_data()
    if data.get("delivery_type") == DeliveryType.METRO:
        await edit_or_send(
            target,
            "🚇 <b>Оформление заказа (шаг 4/7)</b>\n\n"
            "Выберите станцию метро из списка или напишите свою вручную:",
            reply_markup=checkout_metro_kb(),
        )
    else:
        await edit_or_send(
            target,
            "🏠 <b>Оформление заказа (шаг 4/7)</b>\n\n"
            "Введите адрес доставки в Москве (улица, дом, подъезд, квартира):",
            reply_markup=checkout_back_kb("address_or_metro"),
        )


async def _ask_time(target: CallbackQuery | Message, state: FSMContext) -> None:
    await state.set_state(CheckoutState.preferred_time)
    await edit_or_send(
        target,
        "🕒 <b>Оформление заказа (шаг 5/7)</b>\n\n"
        "Укажите удобное время получения (например, «Сегодня после 18:00» или «Завтра 12:00–15:00»):",
        reply_markup=checkout_back_kb("preferred_time"),
    )


async def _ask_comment(target: CallbackQuery | Message, state: FSMContext) -> None:
    await state.set_state(CheckoutState.comment)
    await edit_or_send(
        target,
        "💬 <b>Оформление заказа (шаг 6/7)</b>\n\n"
        "Добавьте комментарий к заказу (пожелания по заменам, домофон и т.д.) или нажмите «Пропустить»:",
        reply_markup=checkout_comment_kb(),
    )


async def _ask_payment(
    target: CallbackQuery | Message, state: FSMContext, settings: Settings
) -> None:
    await state.set_state(CheckoutState.payment_method)
    await edit_or_send(
        target,
        "💳 <b>Оформление заказа (шаг 7/7)</b>\n\nВыберите способ оплаты:",
        reply_markup=checkout_payment_kb(settings.online_payment_enabled),
    )


async def _show_confirm(
    target: CallbackQuery | Message,
    state: FSMContext,
    repo: Repository,
    settings: Settings,
    user_tg_id: int,
) -> None:
    await state.set_state(CheckoutState.confirm)
    user = await repo.get_or_create_user(user_tg_id)
    cart_items = await repo.get_cart_items(user.id)
    if not cart_items:
        await state.clear()
        await edit_or_send(target, "🛒 Ваша корзина пуста.", reply_markup=back_home_kb())
        return

    data = await state.get_data()
    items_total = sum(i.product.our_price * i.quantity for i in cart_items)
    delivery_cost = (
        await repo.get_delivery_cost()
        if data.get("delivery_type") == DeliveryType.HOME
        else 0
    )
    available_bonus = await repo.calculate_max_bonus_for_order(user, items_total)
    use_bonus = bool(data.get("use_bonus")) and available_bonus > 0
    applied_bonus = available_bonus if use_bonus else 0
    total = max(0, items_total - applied_bonus) + delivery_cost

    lines = [
        "✅ <b>Проверьте данные заказа:</b>\n",
        f"👤 Имя: {escape(data.get('name'))}",
        f"📞 Телефон: <code>{escape(data.get('phone'))}</code>",
        f"{DELIVERY_TYPE_LABELS.get(data.get('delivery_type', ''), '')}",
        f"📍 Адрес / метро: {escape(data.get('address_or_metro'))}",
        f"🕒 Время: {escape(data.get('preferred_time'))}",
    ]
    if data.get("comment"):
        lines.append(f"💬 Комментарий: {escape(data.get('comment'))}")
    lines.append(
        f"💳 Оплата: {PAYMENT_METHOD_LABELS.get(data.get('payment_method', ''), '')}"
    )

    lines.append("\n<b>Товары:</b>")
    for ci in cart_items:
        lines.append(
            f"• {escape(ci.product.name)} × {ci.quantity} — {fmt_price(ci.product.our_price * ci.quantity)}"
        )

    lines.append(f"\nТовары: {fmt_price(items_total)}")
    if applied_bonus > 0:
        lines.append(f"🎁 Списание бонусов: <b>−{fmt_price(applied_bonus)}</b>")
    elif available_bonus > 0:
        lines.append(f"🎁 Доступно бонусов к списанию: <b>{fmt_price(available_bonus)}</b>")
    lines.append(f"Доставка: {fmt_price(delivery_cost)}")
    lines.append(f"<b>Итого к оплате: {fmt_price(total)}</b>")
    lines.append(
        "\n<i>Нажимая «Подтвердить заказ», вы соглашаетесь с политикой обработки персональных данных.</i>"
    )
    await edit_or_send(
        target,
        "\n".join(lines),
        reply_markup=checkout_confirm_kb(
            settings.privacy_policy_url,
            available_bonus=available_bonus,
            use_bonus=use_bonus,
        ),
    )


# ---------------- Entry & Cancel ----------------


@router.callback_query(F.data == "checkout:start")
async def cb_checkout_start(
    call: CallbackQuery, state: FSMContext, repo: Repository
) -> None:
    if not await repo.is_orders_enabled():
        await call.answer(
            "⏸ Приём заказов временно приостановлен. Попробуйте позже.",
            show_alert=True,
        )
        return

    user = await repo.get_or_create_user(call.from_user.id)
    if not await repo.get_cart_items(user.id):
        await call.answer("Корзина пуста", show_alert=True)
        return

    await state.clear()
    await _ask_name(call, state)
    await call.answer()


@router.callback_query(F.data == "co_cancel")
async def cb_checkout_cancel(call: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await edit_or_send(
        call,
        "❌ Оформление заказа отменено. Товары остались в корзине.",
        reply_markup=back_home_kb(),
    )
    await call.answer()


@router.callback_query(F.data.startswith("co_back:"))
async def cb_checkout_back(
    call: CallbackQuery, state: FSMContext, repo: Repository, settings: Settings
) -> None:
    step = (call.data or "").split(":")[1]
    if step == "name":
        await state.clear()
        await edit_or_send(call, "Оформление отменено.", reply_markup=back_home_kb())
    elif step == "phone":
        await _ask_name(call, state)
    elif step == "delivery_type":
        await _ask_phone(call, state)
    elif step == "address_or_metro":
        await _ask_delivery_type(call, state, repo)
    elif step == "preferred_time":
        await _ask_address_or_metro(call, state)
    elif step == "comment":
        await _ask_time(call, state)
    elif step == "payment_method":
        await _ask_comment(call, state)
    elif step == "confirm":
        await _ask_payment(call, state, settings)
    await call.answer()


# ---------------- Steps ----------------


@router.message(CheckoutState.name, F.text)
async def msg_checkout_name(message: Message, state: FSMContext) -> None:
    name = (message.text or "").strip()
    if len(name) < 2:
        await message.answer("Пожалуйста, введите корректное имя.")
        return
    await state.update_data(name=name)
    await _ask_phone(message, state)


@router.message(CheckoutState.phone, F.contact)
async def msg_checkout_phone_contact(
    message: Message, state: FSMContext, repo: Repository
) -> None:
    phone = message.contact.phone_number if message.contact else ""
    await state.update_data(phone=phone)
    await message.answer("Номер принят ✅", reply_markup=ReplyKeyboardRemove())
    await _ask_delivery_type(message, state, repo)


@router.message(CheckoutState.phone, F.text)
async def msg_checkout_phone_text(
    message: Message, state: FSMContext, repo: Repository
) -> None:
    phone = (message.text or "").strip()
    digits = [c for c in phone if c.isdigit()]
    if len(digits) < 10:
        await message.answer("Пожалуйста, введите корректный номер телефона (минимум 10 цифр).")
        return
    await state.update_data(phone=phone)
    await message.answer("Номер принят ✅", reply_markup=ReplyKeyboardRemove())
    await _ask_delivery_type(message, state, repo)


@router.callback_query(CheckoutState.delivery_type, F.data.startswith("co_del:"))
async def cb_checkout_delivery(call: CallbackQuery, state: FSMContext) -> None:
    delivery_type = (call.data or "").split(":")[1]
    if delivery_type not in (DeliveryType.METRO, DeliveryType.HOME):
        await call.answer("Неверный способ получения", show_alert=True)
        return
    await state.update_data(delivery_type=delivery_type)
    await _ask_address_or_metro(call, state)
    await call.answer()


@router.callback_query(CheckoutState.address_or_metro, F.data.startswith("co_metro:"))
async def cb_checkout_metro(call: CallbackQuery, state: FSMContext) -> None:
    station = (call.data or "").split(":", 1)[1]
    await state.update_data(address_or_metro=f"м. {station}")
    await _ask_time(call, state)
    await call.answer()


@router.message(CheckoutState.address_or_metro, F.text)
async def msg_checkout_address(message: Message, state: FSMContext) -> None:
    val = (message.text or "").strip()
    if len(val) < 3:
        await message.answer("Пожалуйста, укажите адрес или станцию метро подробнее.")
        return
    await state.update_data(address_or_metro=val)
    await _ask_time(message, state)


@router.message(CheckoutState.preferred_time, F.text)
async def msg_checkout_time(message: Message, state: FSMContext) -> None:
    val = (message.text or "").strip()
    if len(val) < 2:
        await message.answer("Укажите удобное время получения.")
        return
    await state.update_data(preferred_time=val)
    await _ask_comment(message, state)


@router.callback_query(CheckoutState.comment, F.data == "co_skip_comment")
async def cb_checkout_skip_comment(
    call: CallbackQuery, state: FSMContext, settings: Settings
) -> None:
    await state.update_data(comment=None)
    await _ask_payment(call, state, settings)
    await call.answer()


@router.message(CheckoutState.comment, F.text)
async def msg_checkout_comment(
    message: Message, state: FSMContext, settings: Settings
) -> None:
    await state.update_data(comment=(message.text or "").strip())
    await _ask_payment(message, state, settings)


@router.callback_query(CheckoutState.payment_method, F.data.startswith("co_pay:"))
async def cb_checkout_payment(
    call: CallbackQuery, state: FSMContext, repo: Repository, settings: Settings
) -> None:
    method = (call.data or "").split(":")[1]
    if method not in (PaymentMethod.CASH, PaymentMethod.ONLINE):
        await call.answer("Неверный способ оплаты", show_alert=True)
        return
    await state.update_data(payment_method=method)
    await _show_confirm(call, state, repo, settings, call.from_user.id)
    await call.answer()


# ---------------- Confirm & Payments ----------------


@router.callback_query(CheckoutState.confirm, F.data == "co_toggle_bonus")
async def cb_checkout_toggle_bonus(
    call: CallbackQuery, state: FSMContext, repo: Repository, settings: Settings
) -> None:
    data = await state.get_data()
    new_val = not bool(data.get("use_bonus"))
    await state.update_data(use_bonus=new_val)
    await _show_confirm(call, state, repo, settings, call.from_user.id)
    await call.answer("Бонусы применены" if new_val else "Списание бонусов отменено")


@router.callback_query(CheckoutState.confirm, F.data == "co_confirm")
async def cb_checkout_confirm(
    call: CallbackQuery,
    state: FSMContext,
    repo: Repository,
    bot: Bot,
    settings: Settings,
) -> None:
    lock = _get_lock(call.from_user.id)
    if lock.locked():
        await call.answer("Заказ уже оформляется, подождите...", show_alert=False)
        return

    async with lock:
        data = await state.get_data()
        if data.get("submitting"):
            await call.answer("Заказ уже оформлен", show_alert=False)
            return

        user = await repo.get_or_create_user(
            call.from_user.id, call.from_user.username, data.get("name")
        )
        await repo.update_user_contact(
            call.from_user.id, name=data.get("name"), phone=data.get("phone")
        )
        cart_items = await repo.get_cart_items(user.id)
        if not cart_items:
            await state.clear()
            await edit_or_send(call, "🛒 Ваша корзина пуста.", reply_markup=back_home_kb())
            await call.answer()
            return

        payment_method = data.get("payment_method", PaymentMethod.CASH)
        use_bonus = bool(data.get("use_bonus"))

        # Online payment via Telegram Payments + YooKassa
        if payment_method == PaymentMethod.ONLINE and settings.online_payment_enabled:
            items_total = sum(i.product.our_price * i.quantity for i in cart_items)
            delivery_cost = (
                await repo.get_delivery_cost()
                if data.get("delivery_type") == DeliveryType.HOME
                else 0
            )
            applied_bonus = (
                await repo.calculate_max_bonus_for_order(user, items_total)
                if use_bonus
                else 0
            )
            payable_goods = max(0, items_total - applied_bonus)
            payable_total = payable_goods + delivery_cost

            if payable_total > 0:
                prices: list[LabeledPrice] = []
                if payable_goods > 0:
                    label = (
                        f"Продукты (бонус −{fmt_price(applied_bonus)})"
                        if applied_bonus > 0
                        else "Продукты"
                    )
                    prices.append(LabeledPrice(label=label, amount=payable_goods))
                if delivery_cost > 0:
                    prices.append(LabeledPrice(label="Доставка", amount=delivery_cost))

                await state.update_data(submitting=True, applied_bonus=applied_bonus)
                await bot.send_invoice(
                    chat_id=call.from_user.id,
                    title="Оплата заказа продуктов",
                    description=f"Заказ на сумму {fmt_price(payable_total)}",
                    payload=f"order_pay:{call.from_user.id}",
                    provider_token=settings.yookassa_provider_token,
                    currency="RUB",
                    prices=prices,
                )
                await call.answer("Счёт на оплату отправлен")
                return

        # Cash payment (or 100% covered by bonus): create order immediately
        await state.update_data(submitting=True)
        order = await repo.create_order_from_cart(
            user=user,
            customer_name=data["name"],
            customer_phone=data["phone"],
            delivery_type=data["delivery_type"],
            address_or_metro=data["address_or_metro"],
            preferred_time=data["preferred_time"],
            comment=data.get("comment"),
            payment_method=PaymentMethod.CASH if payment_method != PaymentMethod.ONLINE else PaymentMethod.ONLINE,
            payment_status=PaymentStatus.PENDING,
            use_bonus=use_bonus,
        )
        await state.clear()

        if not order:
            await edit_or_send(
                call, "Не удалось создать заказ — корзина пуста.", reply_markup=back_home_kb()
            )
            await call.answer()
            return

        paid_note = (
            "Оплачено бонусами ✅"
            if order.total_amount == 0
            else f"Итого к оплате при получении: <b>{fmt_price(order.total_amount)}</b>"
        )
        await edit_or_send(
            call,
            f"✅ <b>Заказ №{escape(order.number)} принят</b>, скоро с вами свяжемся!\n\n{paid_note}",
            reply_markup=back_home_kb(),
        )
        await notify_admins_new_order(bot, repo, settings, order)
        await call.answer("Заказ оформлен!")


@router.pre_checkout_query()
async def on_pre_checkout(query: PreCheckoutQuery, repo: Repository) -> None:
    if not await repo.is_orders_enabled():
        await query.answer(ok=False, error_message="Приём заказов временно приостановлен.")
        return
    user = await repo.get_or_create_user(query.from_user.id)
    cart_items = await repo.get_cart_items(user.id)
    if not cart_items:
        await query.answer(ok=False, error_message="Ваша корзина пуста.")
        return
    await query.answer(ok=True)


@router.message(F.successful_payment)
async def on_successful_payment(
    message: Message,
    state: FSMContext,
    repo: Repository,
    bot: Bot,
    settings: Settings,
) -> None:
    if not message.from_user or not message.successful_payment:
        return
    payment_id = message.successful_payment.provider_payment_charge_id
    # Idempotency guard against duplicate Telegram payment updates
    if payment_id and await repo.get_order_by_payment_id(payment_id):
        return

    data = await state.get_data()
    user = await repo.get_or_create_user(message.from_user.id, message.from_user.username)

    order = await repo.create_order_from_cart(
        user=user,
        customer_name=data.get("name", user.name or "Клиент"),
        customer_phone=data.get("phone", user.phone or ""),
        delivery_type=data.get("delivery_type", DeliveryType.METRO),
        address_or_metro=data.get("address_or_metro", ""),
        preferred_time=data.get("preferred_time", ""),
        comment=data.get("comment"),
        payment_method=PaymentMethod.ONLINE,
        payment_status=PaymentStatus.PAID,
        yookassa_payment_id=payment_id,
        use_bonus=bool(data.get("use_bonus")),
        bonus_amount=data.get("applied_bonus"),
    )
    await state.clear()

    if order:
        await message.answer(
            f"✅ <b>Оплата прошла! Заказ №{escape(order.number)} принят</b>, скоро с вами свяжемся!",
            reply_markup=back_home_kb(),
        )
        await notify_admins_new_order(bot, repo, settings, order)
