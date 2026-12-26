from __future__ import annotations

import math

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.config import Settings
from bot.db.models import REFERRAL_TX_LABELS, OrderStatus
from bot.db.repository import (
    SETTING_HELP_TEXT,
    SETTING_WELCOME_TEXT,
    Repository,
)
from bot.keyboards.customer import (
    back_home_kb,
    cart_kb,
    categories_kb,
    main_menu_kb,
    product_card_kb,
    products_page_kb,
    referral_kb,
    search_results_kb,
    user_order_detail_kb,
    user_orders_kb,
)
from bot.services.notifications import notify_referrer_new_referral
from bot.states import SearchState
from bot.utils.formatting import (
    edit_or_send,
    escape,
    fmt_percent,
    fmt_price,
    render_order_card,
    render_product_card,
)

router = Router(name="customer")

PAGE_SIZE = 6
_BOT_USERNAME_CACHE: str = ""


async def _get_bot_username(bot: Bot, settings: Settings) -> str:
    global _BOT_USERNAME_CACHE
    if settings.bot_username.strip():
        return settings.bot_username.strip().lstrip("@")
    if not _BOT_USERNAME_CACHE:
        try:
            me = await bot.get_me()
            _BOT_USERNAME_CACHE = me.username or ""
        except Exception:
            pass
    return _BOT_USERNAME_CACHE


async def _show_home(
    target: Message | CallbackQuery,
    repo: Repository,
    settings: Settings,
    user_tg_id: int,
) -> None:
    welcome = await repo.get_setting(SETTING_WELCOME_TEXT)
    is_admin = user_tg_id in settings.admin_ids
    await edit_or_send(
        target,
        welcome,
        reply_markup=main_menu_kb(is_admin=is_admin, webapp_url=settings.webapp_url),
    )


@router.message(CommandStart())
async def cmd_start(
    message: Message,
    command: CommandObject,
    state: FSMContext,
    repo: Repository,
    bot: Bot,
    settings: Settings,
) -> None:
    await state.clear()
    if message.from_user:
        user = await repo.get_or_create_user(
            telegram_id=message.from_user.id,
            username=message.from_user.username,
            name=message.from_user.full_name,
        )
        arg = (command.args or "").strip()
        if arg.lower().startswith("ref_"):
            code = arg[4:].strip()
            ok, _msg, referrer = await repo.bind_referrer(user.id, code)
            if ok and referrer is not None:
                eff_pct = await repo.get_effective_referral_percent(referrer)
                invited_name = message.from_user.full_name or message.from_user.username or "новый клиент"
                await notify_referrer_new_referral(bot, referrer.telegram_id, invited_name, eff_pct)
                await message.answer(
                    "🎁 <b>Вы перешли по приглашению друга!</b>\n"
                    "Реферальная привязка активирована — делайте покупки, а также приглашайте своих друзей в разделе «🎁 Рефералы»."
                )
        await _show_home(message, repo, settings, message.from_user.id)


@router.callback_query(F.data == "noop")
async def cb_noop(call: CallbackQuery) -> None:
    await call.answer()


@router.callback_query(F.data == "menu:home")
async def cb_home(
    call: CallbackQuery,
    state: FSMContext,
    repo: Repository,
    settings: Settings,
) -> None:
    await state.clear()
    await _show_home(call, repo, settings, call.from_user.id)
    await call.answer()


# ---------------- Catalog ----------------


@router.callback_query(F.data == "menu:catalog")
async def cb_catalog(call: CallbackQuery, state: FSMContext, repo: Repository) -> None:
    await state.clear()
    categories = await repo.list_categories(only_active=True)
    if not categories:
        await edit_or_send(
            call,
            "🛍 <b>Каталог пока пуст.</b>\nЗагляните чуть позже — мы скоро добавим товары!",
            reply_markup=back_home_kb(),
        )
    else:
        await edit_or_send(
            call,
            "🛍 <b>Каталог товаров</b>\nВыберите категорию:",
            reply_markup=categories_kb(categories),
        )
    await call.answer()


@router.callback_query(F.data.startswith("cat:"))
async def cb_category_products(call: CallbackQuery, repo: Repository) -> None:
    parts = (call.data or "").split(":")
    category_id = int(parts[1])
    page = int(parts[2]) if len(parts) > 2 else 0

    category = await repo.get_category(category_id)
    if not category or not category.is_active:
        await call.answer("Категория недоступна", show_alert=True)
        return

    products, total = await repo.list_products_by_category(
        category_id, only_active=True, offset=page * PAGE_SIZE, limit=PAGE_SIZE
    )
    total_pages = max(1, math.ceil(total / PAGE_SIZE))

    if not products:
        await edit_or_send(
            call,
            f"📂 <b>{escape(category.name)}</b>\n\nВ этой категории пока нет доступных товаров.",
            reply_markup=products_page_kb([], category_id, 0, 1),
        )
    else:
        await edit_or_send(
            call,
            f"📂 <b>{escape(category.name)}</b> (стр. {page + 1}/{total_pages})\nВыберите товар:",
            reply_markup=products_page_kb(products, category_id, page, total_pages),
        )
    await call.answer()


@router.callback_query(F.data.startswith("prod:"))
async def cb_product_card(call: CallbackQuery, repo: Repository) -> None:
    parts = (call.data or "").split(":")
    product_id = int(parts[1])
    category_id = int(parts[2]) if len(parts) > 2 else 0
    page = int(parts[3]) if len(parts) > 3 else 0

    product = await repo.get_product(product_id)
    if not product or not product.is_active:
        await call.answer("Товар больше недоступен", show_alert=True)
        return

    user = await repo.get_or_create_user(
        call.from_user.id, call.from_user.username, call.from_user.full_name
    )
    qty = await repo.get_cart_item_qty(user.id, product.id)
    caption = render_product_card(product, cart_qty=qty)
    kb = product_card_kb(product.id, qty, category_id, page)

    if product.photo_file_id and isinstance(call.message, Message):
        try:
            await call.message.delete()
        except TelegramBadRequest:
            pass
        await call.message.answer_photo(
            photo=product.photo_file_id, caption=caption, reply_markup=kb
        )
    else:
        await edit_or_send(call, caption, reply_markup=kb)
    await call.answer()


@router.callback_query(F.data.startswith("cart_adj:"))
async def cb_cart_adjust_from_card(call: CallbackQuery, repo: Repository) -> None:
    parts = (call.data or "").split(":")
    product_id = int(parts[1])
    delta = int(parts[2])
    category_id = int(parts[3]) if len(parts) > 3 else 0
    page = int(parts[4]) if len(parts) > 4 else 0

    product = await repo.get_product(product_id)
    if not product or not product.is_active:
        await call.answer("Товар недоступен", show_alert=True)
        return

    user = await repo.get_or_create_user(
        call.from_user.id, call.from_user.username, call.from_user.full_name
    )
    new_qty = await repo.set_cart_item_qty(user.id, product.id, delta)
    caption = render_product_card(product, cart_qty=new_qty)
    kb = product_card_kb(product.id, new_qty, category_id, page)

    if isinstance(call.message, Message) and call.message.photo:
        try:
            await call.message.edit_caption(caption=caption, reply_markup=kb)
        except TelegramBadRequest:
            pass
    else:
        await edit_or_send(call, caption, reply_markup=kb)
    await call.answer("Обновлено" if new_qty else "Удалено из корзины")


# ---------------- Search ----------------


@router.callback_query(F.data == "menu:search")
async def cb_search_start(call: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(SearchState.waiting_query)
    await edit_or_send(
        call,
        "🔍 <b>Поиск по каталогу</b>\n\nНапишите название товара (или его часть):",
        reply_markup=back_home_kb(),
    )
    await call.answer()


@router.message(SearchState.waiting_query, F.text)
async def msg_search_query(message: Message, state: FSMContext, repo: Repository) -> None:
    query = (message.text or "").strip()
    if len(query) < 2:
        await message.answer("Введите хотя бы 2 символа для поиска.")
        return

    await state.clear()
    products = await repo.search_products(query, only_active=True, limit=20)
    if not products:
        await message.answer(
            f"По запросу «<b>{escape(query)}</b>» ничего не нашлось.",
            reply_markup=search_results_kb([]),
        )
        return

    await message.answer(
        f"🔍 Результаты по запросу «<b>{escape(query)}</b>» ({len(products)}):",
        reply_markup=search_results_kb(products),
    )


# ---------------- Cart ----------------


async def _render_cart_view(
    target: CallbackQuery | Message, repo: Repository, user_tg_id: int
) -> None:
    user = await repo.get_or_create_user(user_tg_id)
    items = await repo.get_cart_items(user.id)
    if not items:
        await edit_or_send(
            target,
            "🛒 <b>Ваша корзина пуста</b>\n\nДобавьте продукты из каталога.",
            reply_markup=cart_kb([]),
        )
        return

    delivery_cost = await repo.get_delivery_cost()
    items_total = sum(i.product.our_price * i.quantity for i in items)
    lines = ["🛒 <b>Ваша корзина:</b>\n"]
    for idx, ci in enumerate(items, 1):
        sub = fmt_price(ci.product.our_price * ci.quantity)
        lines.append(f"{idx}. {escape(ci.product.name)} × {ci.quantity} — <b>{sub}</b>")

    lines.append(f"\nТовары: <b>{fmt_price(items_total)}</b>")
    lines.append(
        f"Доставка: <b>0 ₽</b> (встреча у метро) или <b>{fmt_price(delivery_cost)}</b> (до дома)"
    )
    await edit_or_send(target, "\n".join(lines), reply_markup=cart_kb(items))


@router.callback_query(F.data == "menu:cart")
async def cb_cart(call: CallbackQuery, state: FSMContext, repo: Repository) -> None:
    await state.clear()
    await _render_cart_view(call, repo, call.from_user.id)
    await call.answer()


@router.callback_query(F.data.startswith("cart_item:"))
async def cb_cart_item_adj(call: CallbackQuery, repo: Repository) -> None:
    parts = (call.data or "").split(":")
    product_id = int(parts[1])
    delta = int(parts[2])
    user = await repo.get_or_create_user(call.from_user.id)
    await repo.set_cart_item_qty(user.id, product_id, delta)
    await _render_cart_view(call, repo, call.from_user.id)
    await call.answer()


@router.callback_query(F.data.startswith("cart_del:"))
async def cb_cart_item_del(call: CallbackQuery, repo: Repository) -> None:
    product_id = int((call.data or "").split(":")[1])
    user = await repo.get_or_create_user(call.from_user.id)
    await repo.remove_cart_item(user.id, product_id)
    await _render_cart_view(call, repo, call.from_user.id)
    await call.answer("Позиция удалена")


@router.callback_query(F.data == "cart:clear")
async def cb_cart_clear(call: CallbackQuery, repo: Repository) -> None:
    user = await repo.get_or_create_user(call.from_user.id)
    await repo.clear_cart(user.id)
    await _render_cart_view(call, repo, call.from_user.id)
    await call.answer("Корзина очищена")


# ---------------- My Orders ----------------


@router.callback_query(F.data == "menu:orders")
async def cb_my_orders(call: CallbackQuery, state: FSMContext, repo: Repository) -> None:
    await state.clear()
    user = await repo.get_or_create_user(call.from_user.id)
    orders = await repo.list_user_orders(user.id)
    if not orders:
        await edit_or_send(
            call,
            "📦 <b>Мои заказы</b>\n\nУ вас пока нет заказов.",
            reply_markup=back_home_kb(),
        )
    else:
        await edit_or_send(
            call,
            "📦 <b>Мои заказы</b>\nВыберите заказ для просмотра:",
            reply_markup=user_orders_kb(orders),
        )
    await call.answer()


@router.callback_query(F.data.startswith("myorder:"))
async def cb_my_order_detail(call: CallbackQuery, repo: Repository) -> None:
    order_id = int((call.data or "").split(":")[1])
    user = await repo.get_or_create_user(call.from_user.id)
    order = await repo.get_order(order_id)
    if not order or order.user_id != user.id:
        await call.answer("Заказ не найден", show_alert=True)
        return
    await edit_or_send(
        call,
        render_order_card(order, for_admin=False),
        reply_markup=user_order_detail_kb(order),
    )
    await call.answer()


@router.callback_query(F.data.startswith("myorder_cancel:"))
async def cb_my_order_cancel(
    call: CallbackQuery, repo: Repository, bot: Bot, settings: Settings
) -> None:
    order_id = int((call.data or "").split(":")[1])
    user = await repo.get_or_create_user(call.from_user.id)
    order = await repo.get_order(order_id)
    if not order or order.user_id != user.id:
        await call.answer("Заказ не найден", show_alert=True)
        return
    if order.status != OrderStatus.NEW:
        await call.answer(
            "Отменить заказ самостоятельно можно только пока он в статусе «Новый».",
            show_alert=True,
        )
        return

    updated = await repo.update_order_status(
        order.id, OrderStatus.CANCELLED, cancel_reason="Отменён покупателем"
    )
    if updated:
        await edit_or_send(
            call,
            render_order_card(updated, for_admin=False),
            reply_markup=user_order_detail_kb(updated),
        )
        # Notify admins
        for admin_id in settings.admin_ids:
            try:
                await bot.send_message(
                    admin_id,
                    f"❌ Покупатель отменил заказ <b>№{escape(updated.number)}</b>.",
                )
            except Exception:
                pass
    await call.answer("Заказ отменён")


# ---------------- Referral Program ----------------


async def _render_referral_view(
    target: CallbackQuery | Message,
    repo: Repository,
    bot: Bot,
    settings: Settings,
    user_tg_id: int,
    username: str | None = None,
    full_name: str | None = None,
) -> None:
    user = await repo.get_or_create_user(user_tg_id, username=username, name=full_name)
    summary = await repo.get_user_referral_summary(user.id)
    bot_username = await _get_bot_username(bot, settings)
    ref_code = summary["referral_code"]
    ref_link = f"https://t.me/{bot_username}?start=ref_{ref_code}" if bot_username else None

    status_line = (
        f"Ставка вознаграждения: <b>{fmt_percent(summary['effective_percent'])}</b>"
        + (" <i>(персональная)</i>" if summary["custom_percent"] is not None else "")
        if summary["referral_enabled"]
        else "⏸ <i>Реферальная программа временно приостановлена</i>"
    )
    lines = [
        "🎁 <b>Реферальная программа</b>\n",
        status_line,
        f"Оплата бонусами: до <b>{fmt_percent(summary['max_pay_percent'])}</b> от суммы товаров\n",
        f"💰 Бонусный баланс: <b>{fmt_price(summary['balance'])}</b>",
        f"🏆 Всего заработано: <b>{fmt_price(summary['total_earned'])}</b>",
        f"👥 Приглашено друзей: <b>{summary['invited_count']}</b> (с заказами: {summary['active_invited_count']})\n",
        f"🔑 Ваш код: <code>{escape(ref_code)}</code>",
    ]
    if ref_link:
        lines.append(f"🔗 Ваша ссылка:\n<code>{escape(ref_link)}</code>")
    lines.append(
        "\n<i>Делитесь ссылкой с друзьями — после каждого выполненного заказа друга вы получаете бонусы, которыми можно оплачивать свои заказы!</i>"
    )

    txs = summary.get("transactions", [])[:5]
    if txs:
        lines.append("\n<b>Последние операции:</b>")
        for tx in txs:
            sign = "+" if tx["amount"] > 0 else ""
            lbl = REFERRAL_TX_LABELS.get(tx["tx_type"], tx["tx_type"])
            lines.append(f"• {lbl}: <b>{sign}{fmt_price(tx['amount'])}</b>")

    await edit_or_send(target, "\n".join(lines), reply_markup=referral_kb(ref_link))


@router.message(Command("ref"))
async def cmd_referral(
    message: Message,
    state: FSMContext,
    repo: Repository,
    bot: Bot,
    settings: Settings,
) -> None:
    await state.clear()
    if message.from_user:
        await _render_referral_view(
            message,
            repo,
            bot,
            settings,
            message.from_user.id,
            username=message.from_user.username,
            full_name=message.from_user.full_name,
        )


@router.callback_query(F.data == "menu:referral")
async def cb_referral(
    call: CallbackQuery,
    state: FSMContext,
    repo: Repository,
    bot: Bot,
    settings: Settings,
) -> None:
    await state.clear()
    await _render_referral_view(
        call,
        repo,
        bot,
        settings,
        call.from_user.id,
        username=call.from_user.username,
        full_name=call.from_user.full_name,
    )
    await call.answer()


# ---------------- Help ----------------


@router.callback_query(F.data == "menu:help")
async def cb_help(call: CallbackQuery, repo: Repository, settings: Settings) -> None:
    help_text = await repo.get_setting(SETTING_HELP_TEXT)
    full_text = (
        f"{help_text}\n\n"
        f"📩 Связь с администратором: {escape(settings.support_contact)}\n"
        f"📄 <a href=\"{escape(settings.privacy_policy_url)}\">Политика обработки персональных данных</a>"
    )
    await edit_or_send(call, full_text, reply_markup=back_home_kb())
    await call.answer()
