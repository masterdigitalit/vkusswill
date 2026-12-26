from __future__ import annotations

import math

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import BaseFilter, Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.config import Settings
from bot.db.models import OrderStatus
from bot.db.repository import (
    SETTING_DELIVERY_COST,
    SETTING_HELP_TEXT,
    SETTING_ORDERS_ENABLED,
    SETTING_REFERRAL_ENABLED,
    SETTING_WELCOME_TEXT,
    Repository,
)
from bot.keyboards.admin import (
    admin_back_kb,
    admin_categories_kb,
    admin_category_detail_kb,
    admin_choose_category_kb,
    admin_menu_kb,
    admin_order_detail_kb,
    admin_order_oos_kb,
    admin_orders_filter_kb,
    admin_orders_list_kb,
    admin_product_detail_kb,
    admin_products_list_kb,
    admin_products_menu_kb,
    admin_referrals_kb,
    admin_settings_kb,
)
from bot.services.notifications import (
    notify_customer_status_change,
    notify_referrer_reward,
    update_admin_messages_order_taken,
)
from bot.states import (
    AdminCategoryState,
    AdminOrderState,
    AdminProductState,
    AdminReferralState,
    AdminSettingsState,
)
from bot.utils.formatting import (
    edit_or_send,
    escape,
    fmt_percent,
    fmt_price,
    parse_price_to_kopecks,
    render_order_card,
    render_product_card,
)


class IsAdminFilter(BaseFilter):
    async def __call__(self, event: Message | CallbackQuery, settings: Settings) -> bool:
        user = event.from_user
        return bool(user and user.id in settings.admin_ids)


router = Router(name="admin")
router.message.filter(IsAdminFilter())
router.callback_query.filter(IsAdminFilter())

PAGE_SIZE = 8


# ---------------- Main Admin Menu ----------------


@router.message(Command("admin"))
async def cmd_admin(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("⚙️ <b>Админ-панель</b>\nВыберите раздел:", reply_markup=admin_menu_kb())


@router.callback_query(F.data == "adm:menu")
async def cb_admin_menu(call: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await edit_or_send(call, "⚙️ <b>Админ-панель</b>\nВыберите раздел:", reply_markup=admin_menu_kb())
    await call.answer()


# ---------------- Categories ----------------


@router.callback_query(F.data == "adm:categories")
async def cb_adm_categories(call: CallbackQuery, state: FSMContext, repo: Repository) -> None:
    await state.clear()
    cats = await repo.list_categories(only_active=False)
    await edit_or_send(
        call,
        "📂 <b>Управление категориями</b>\n✅ — видна покупателям, 🙈 — скрыта:",
        reply_markup=admin_categories_kb(cats),
    )
    await call.answer()


@router.callback_query(F.data == "adm_cat_add")
async def cb_adm_cat_add(call: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AdminCategoryState.add_name)
    await edit_or_send(
        call, "Введите название новой категории:", reply_markup=admin_back_kb("adm:categories")
    )
    await call.answer()


@router.message(AdminCategoryState.add_name, F.text)
async def msg_adm_cat_add(message: Message, state: FSMContext, repo: Repository) -> None:
    name = (message.text or "").strip()
    if len(name) < 2:
        await message.answer("Слишком короткое название.")
        return
    await repo.create_category(name)
    await state.clear()
    cats = await repo.list_categories(only_active=False)
    await message.answer(f"✅ Категория «{escape(name)}» добавлена!", reply_markup=admin_categories_kb(cats))


@router.callback_query(F.data.startswith("adm_cat:"))
async def cb_adm_cat_detail(call: CallbackQuery, repo: Repository) -> None:
    cat_id = int((call.data or "").split(":")[1])
    cat = await repo.get_category(cat_id)
    if not cat:
        await call.answer("Категория не найдена", show_alert=True)
        return
    status = "Активна" if cat.is_active else "Скрыта"
    await edit_or_send(
        call,
        f"📂 <b>{escape(cat.name)}</b>\nПорядок сортировки: <b>{cat.sort_order}</b>\nСтатус: {status}",
        reply_markup=admin_category_detail_kb(cat),
    )
    await call.answer()


@router.callback_query(F.data.startswith("adm_cat_tog:"))
async def cb_adm_cat_toggle(call: CallbackQuery, repo: Repository) -> None:
    cat_id = int((call.data or "").split(":")[1])
    cat = await repo.get_category(cat_id)
    if not cat:
        await call.answer("Не найдено", show_alert=True)
        return
    cat = await repo.update_category(cat_id, is_active=not cat.is_active)
    if cat:
        status = "Активна" if cat.is_active else "Скрыта"
        await edit_or_send(
            call,
            f"📂 <b>{escape(cat.name)}</b>\nПорядок сортировки: <b>{cat.sort_order}</b>\nСтатус: {status}",
            reply_markup=admin_category_detail_kb(cat),
        )
    await call.answer("Обновлено")


@router.callback_query(F.data.startswith("adm_cat_ren:"))
async def cb_adm_cat_rename(call: CallbackQuery, state: FSMContext) -> None:
    cat_id = int((call.data or "").split(":")[1])
    await state.set_state(AdminCategoryState.rename_name)
    await state.update_data(cat_id=cat_id)
    await edit_or_send(call, "Введите новое название категории:", reply_markup=admin_back_kb(f"adm_cat:{cat_id}"))
    await call.answer()


@router.message(AdminCategoryState.rename_name, F.text)
async def msg_adm_cat_rename(message: Message, state: FSMContext, repo: Repository) -> None:
    data = await state.get_data()
    cat = await repo.update_category(data["cat_id"], name=(message.text or "").strip())
    await state.clear()
    if cat:
        await message.answer(
            f"✅ Категория переименована в «{escape(cat.name)}».",
            reply_markup=admin_category_detail_kb(cat),
        )


@router.callback_query(F.data.startswith("adm_cat_ord:"))
async def cb_adm_cat_order(call: CallbackQuery, state: FSMContext) -> None:
    cat_id = int((call.data or "").split(":")[1])
    await state.set_state(AdminCategoryState.sort_order)
    await state.update_data(cat_id=cat_id)
    await edit_or_send(
        call,
        "Введите число для сортировки (меньше = выше в списке, например 10, 20, 30):",
        reply_markup=admin_back_kb(f"adm_cat:{cat_id}"),
    )
    await call.answer()


@router.message(AdminCategoryState.sort_order, F.text)
async def msg_adm_cat_order(message: Message, state: FSMContext, repo: Repository) -> None:
    try:
        order_val = int((message.text or "").strip())
    except ValueError:
        await message.answer("Введите целое число.")
        return
    data = await state.get_data()
    cat = await repo.update_category(data["cat_id"], sort_order=order_val)
    await state.clear()
    if cat:
        await message.answer(
            f"✅ Порядок сортировки обновлён: {cat.sort_order}",
            reply_markup=admin_category_detail_kb(cat),
        )


# ---------------- Products ----------------


@router.callback_query(F.data == "adm:products")
async def cb_adm_products(call: CallbackQuery, state: FSMContext, repo: Repository) -> None:
    await state.clear()
    cats = await repo.list_categories(only_active=False)
    await edit_or_send(
        call,
        "🛒 <b>Управление товарами</b>\nВыберите категорию или добавьте новый товар:",
        reply_markup=admin_products_menu_kb(cats),
    )
    await call.answer()


@router.callback_query(F.data.startswith("adm_pcat:"))
async def cb_adm_products_in_cat(call: CallbackQuery, repo: Repository) -> None:
    parts = (call.data or "").split(":")
    cat_id = int(parts[1])
    page = int(parts[2]) if len(parts) > 2 else 0
    cat = await repo.get_category(cat_id)
    products, total = await repo.list_products_by_category(
        cat_id, only_active=False, offset=page * PAGE_SIZE, limit=PAGE_SIZE
    )
    total_pages = max(1, math.ceil(total / PAGE_SIZE))
    title = escape(cat.name) if cat else f"Категория #{cat_id}"
    await edit_or_send(
        call,
        f"📂 <b>{title}</b> — всего товаров: {total}",
        reply_markup=admin_products_list_kb(products, cat_id, page, total_pages),
    )
    await call.answer()


@router.callback_query(F.data == "adm_prod_search")
async def cb_adm_prod_search(call: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AdminProductState.search_query)
    await edit_or_send(
        call, "🔍 Введите название товара для поиска:", reply_markup=admin_back_kb("adm:products")
    )
    await call.answer()


@router.message(AdminProductState.search_query, F.text)
async def msg_adm_prod_search(message: Message, state: FSMContext, repo: Repository) -> None:
    await state.clear()
    products = await repo.search_products((message.text or "").strip(), only_active=False, limit=20)
    await message.answer(
        f"🔍 Найдено товаров: {len(products)}",
        reply_markup=admin_products_list_kb(products, 0, 0, 1),
    )


@router.callback_query(F.data.startswith("adm_prod:"))
async def cb_adm_prod_detail(call: CallbackQuery, repo: Repository) -> None:
    prod_id = int((call.data or "").split(":")[1])
    prod = await repo.get_product(prod_id)
    if not prod:
        await call.answer("Товар не найден", show_alert=True)
        return
    status = "✅ Активен" if prod.is_active else "🙈 Скрыт"
    text = f"{render_product_card(prod)}\n\nСтатус: <b>{status}</b>"
    await edit_or_send(call, text, reply_markup=admin_product_detail_kb(prod))
    await call.answer()


@router.callback_query(F.data.startswith("adm_ptog:"))
async def cb_adm_prod_toggle(call: CallbackQuery, repo: Repository) -> None:
    prod_id = int((call.data or "").split(":")[1])
    prod = await repo.get_product(prod_id)
    if not prod:
        await call.answer("Не найдено", show_alert=True)
        return
    prod = await repo.update_product(prod_id, is_active=not prod.is_active)
    if prod:
        status = "✅ Активен" if prod.is_active else "🙈 Скрыт"
        await edit_or_send(
            call,
            f"{render_product_card(prod)}\n\nСтатус: <b>{status}</b>",
            reply_markup=admin_product_detail_kb(prod),
        )
    await call.answer("Статус обновлён")


@router.callback_query(F.data.startswith("adm_pdel:"))
async def cb_adm_prod_delete(call: CallbackQuery, repo: Repository) -> None:
    prod_id = int((call.data or "").split(":")[1])
    await repo.delete_product(prod_id)
    cats = await repo.list_categories(only_active=False)
    await edit_or_send(call, "🗑 Товар удалён.", reply_markup=admin_products_menu_kb(cats))
    await call.answer("Удалено")


# ---- Add Product Wizard ----


@router.callback_query(F.data == "adm_prod_add")
async def cb_adm_prod_add(call: CallbackQuery, state: FSMContext, repo: Repository) -> None:
    cats = await repo.list_categories(only_active=False)
    if not cats:
        await call.answer("Сначала создайте хотя бы одну категорию!", show_alert=True)
        return
    await state.set_state(AdminProductState.category)
    await edit_or_send(
        call,
        "➕ <b>Новый товар (шаг 1/7)</b>\nВыберите категорию:",
        reply_markup=admin_choose_category_kb(cats),
    )
    await call.answer()


@router.callback_query(AdminProductState.category, F.data.startswith("adm_padd_cat:"))
async def cb_adm_padd_cat(call: CallbackQuery, state: FSMContext) -> None:
    cat_id = int((call.data or "").split(":")[1])
    await state.update_data(category_id=cat_id)
    await state.set_state(AdminProductState.name)
    await edit_or_send(
        call, "➕ <b>Новый товар (шаг 2/7)</b>\nВведите название товара:", reply_markup=admin_back_kb("adm:products")
    )
    await call.answer()


@router.message(AdminProductState.name, F.text)
async def msg_adm_padd_name(message: Message, state: FSMContext) -> None:
    await state.update_data(name=(message.text or "").strip())
    await state.set_state(AdminProductState.photo)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⏭ Без фото", callback_data="adm_padd_skip_photo")],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="adm:products")],
        ]
    )
    await message.answer("➕ <b>Новый товар (шаг 3/7)</b>\nОтправьте фото товара:", reply_markup=kb)


@router.callback_query(AdminProductState.photo, F.data == "adm_padd_skip_photo")
async def cb_adm_padd_skip_photo(call: CallbackQuery, state: FSMContext) -> None:
    await state.update_data(photo_file_id=None)
    await state.set_state(AdminProductState.weight)
    await edit_or_send(
        call,
        "➕ <b>Новый товар (шаг 4/7)</b>\nВведите вес/объём (например, «500 г» или «1 л»):",
        reply_markup=admin_back_kb("adm:products"),
    )
    await call.answer()


@router.message(AdminProductState.photo, F.photo)
async def msg_adm_padd_photo(message: Message, state: FSMContext) -> None:
    file_id = message.photo[-1].file_id if message.photo else None
    await state.update_data(photo_file_id=file_id)
    await state.set_state(AdminProductState.weight)
    await message.answer(
        "➕ <b>Новый товар (шаг 4/7)</b>\nВведите вес/объём (например, «500 г» или «1 л»):",
        reply_markup=admin_back_kb("adm:products"),
    )


@router.message(AdminProductState.weight, F.text)
async def msg_adm_padd_weight(message: Message, state: FSMContext) -> None:
    await state.update_data(weight=(message.text or "").strip())
    await state.set_state(AdminProductState.vv_price)
    await message.answer(
        "➕ <b>Новый товар (шаг 5/7)</b>\nВведите цену во ВкусВилле (в рублях, например 240):",
        reply_markup=admin_back_kb("adm:products"),
    )


@router.message(AdminProductState.vv_price, F.text)
async def msg_adm_padd_vv_price(message: Message, state: FSMContext) -> None:
    vv_kopecks = parse_price_to_kopecks(message.text or "")
    if vv_kopecks is None or vv_kopecks <= 0:
        await message.answer("Введите корректную цену числом (например, 240 или 199.50).")
        return
    default_our = vv_kopecks // 2
    await state.update_data(vv_price=vv_kopecks, default_our_price=default_our)
    await state.set_state(AdminProductState.our_price)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"✅ Оставить 50% ({fmt_price(default_our)})",
                    callback_data="adm_padd_default_price",
                )
            ],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="adm:products")],
        ]
    )
    await message.answer(
        f"➕ <b>Новый товар (шаг 6/7)</b>\n"
        f"Наша цена по умолчанию (50%): <b>{fmt_price(default_our)}</b>.\n"
        f"Нажмите кнопку ниже или введите свою цену в рублях:",
        reply_markup=kb,
    )


async def _ask_padd_description(target: CallbackQuery | Message, state: FSMContext) -> None:
    await state.set_state(AdminProductState.description)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⏭ Пропустить описание", callback_data="adm_padd_skip_desc")],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="adm:products")],
        ]
    )
    await edit_or_send(
        target,
        "➕ <b>Новый товар (шаг 7/7)</b>\nВведите описание товара или нажмите «Пропустить»:",
        reply_markup=kb,
    )


@router.callback_query(AdminProductState.our_price, F.data == "adm_padd_default_price")
async def cb_adm_padd_default_price(call: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    await state.update_data(our_price=data["default_our_price"])
    await _ask_padd_description(call, state)
    await call.answer()


@router.message(AdminProductState.our_price, F.text)
async def msg_adm_padd_our_price(message: Message, state: FSMContext) -> None:
    kopecks = parse_price_to_kopecks(message.text or "")
    if kopecks is None or kopecks <= 0:
        await message.answer("Введите корректную цену числом.")
        return
    await state.update_data(our_price=kopecks)
    await _ask_padd_description(message, state)


async def _show_padd_confirm(target: CallbackQuery | Message, state: FSMContext) -> None:
    await state.set_state(AdminProductState.confirm)
    d = await state.get_data()
    text = (
        "✅ <b>Проверьте новый товар:</b>\n\n"
        f"Название: <b>{escape(d['name'])}</b>\n"
        f"Вес/объём: {escape(d['weight'])}\n"
        f"Цена ВкусВилла: <s>{fmt_price(d['vv_price'])}</s>\n"
        f"Наша цена: <b>{fmt_price(d['our_price'])}</b>\n"
        f"Фото: {'есть' if d.get('photo_file_id') else 'нет'}\n"
        f"Описание: {escape(d.get('description') or '—')}"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="💾 Сохранить товар", callback_data="adm_padd_save")],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="adm:products")],
        ]
    )
    await edit_or_send(target, text, reply_markup=kb)


@router.callback_query(AdminProductState.description, F.data == "adm_padd_skip_desc")
async def cb_adm_padd_skip_desc(call: CallbackQuery, state: FSMContext) -> None:
    await state.update_data(description=None)
    await _show_padd_confirm(call, state)
    await call.answer()


@router.message(AdminProductState.description, F.text)
async def msg_adm_padd_desc(message: Message, state: FSMContext) -> None:
    await state.update_data(description=(message.text or "").strip())
    await _show_padd_confirm(message, state)


@router.callback_query(AdminProductState.confirm, F.data == "adm_padd_save")
async def cb_adm_padd_save(call: CallbackQuery, state: FSMContext, repo: Repository) -> None:
    d = await state.get_data()
    prod = await repo.create_product(
        category_id=d["category_id"],
        name=d["name"],
        weight=d["weight"],
        vv_price=d["vv_price"],
        our_price=d["our_price"],
        description=d.get("description"),
        photo_file_id=d.get("photo_file_id"),
    )
    await state.clear()
    await edit_or_send(
        call,
        f"✅ Товар <b>{escape(prod.name)}</b> успешно добавлен!",
        reply_markup=admin_product_detail_kb(prod),
    )
    await call.answer("Сохранено!")


# ---- Edit Product Field ----


@router.callback_query(F.data.startswith("adm_pedit:"))
async def cb_adm_prod_edit(call: CallbackQuery, state: FSMContext) -> None:
    parts = (call.data or "").split(":")
    prod_id, field = int(parts[1]), parts[2]
    await state.set_state(AdminProductState.edit_value)
    await state.update_data(edit_prod_id=prod_id, edit_field=field)
    prompts = {
        "name": "Введите новое название товара:",
        "weight": "Введите новый вес/объём:",
        "vv_price": "Введите новую цену ВкусВилла (в рублях):",
        "our_price": "Введите новую нашу цену (в рублях):",
        "description": "Введите новое описание (или «-» чтобы очистить):",
        "photo": "Отправьте новое фото товара:",
    }
    await edit_or_send(
        call, prompts.get(field, "Введите новое значение:"), reply_markup=admin_back_kb(f"adm_prod:{prod_id}")
    )
    await call.answer()


@router.message(AdminProductState.edit_value)
async def msg_adm_prod_edit_value(message: Message, state: FSMContext, repo: Repository) -> None:
    data = await state.get_data()
    prod_id = data["edit_prod_id"]
    field = data["edit_field"]

    if field == "photo":
        if not message.photo:
            await message.answer("Пожалуйста, отправьте фотографию.")
            return
        value: object = message.photo[-1].file_id
        db_field = "photo_file_id"
    elif field in ("vv_price", "our_price"):
        kopecks = parse_price_to_kopecks(message.text or "")
        if kopecks is None or kopecks <= 0:
            await message.answer("Введите корректную цену числом.")
            return
        value = kopecks
        db_field = field
    elif field == "description":
        txt = (message.text or "").strip()
        value = None if txt == "-" else txt
        db_field = "description"
    else:
        value = (message.text or "").strip()
        db_field = field

    prod = await repo.update_product(prod_id, **{db_field: value})
    await state.clear()
    if prod:
        await message.answer(
            f"✅ Товар обновлён!\n\n{render_product_card(prod)}",
            reply_markup=admin_product_detail_kb(prod),
        )


# ---------------- Orders ----------------


@router.callback_query(F.data == "adm:orders")
async def cb_adm_orders(call: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await edit_or_send(
        call, "📦 <b>Заказы</b>\nВыберите фильтр:", reply_markup=admin_orders_filter_kb()
    )
    await call.answer()


@router.callback_query(F.data.startswith("adm_ords:"))
async def cb_adm_orders_list(call: CallbackQuery, repo: Repository) -> None:
    parts = (call.data or "").split(":")
    filter_key = parts[1]
    page = int(parts[2]) if len(parts) > 2 else 0
    orders, total = await repo.list_orders_by_filter(
        filter_key, offset=page * PAGE_SIZE, limit=PAGE_SIZE
    )
    total_pages = max(1, math.ceil(total / PAGE_SIZE))
    await edit_or_send(
        call,
        f"📦 <b>Заказы ({filter_key})</b> — всего: {total}",
        reply_markup=admin_orders_list_kb(orders, filter_key, page, total_pages),
    )
    await call.answer()


@router.callback_query(F.data.startswith("adm_ord:"))
async def cb_adm_order_detail(call: CallbackQuery, repo: Repository) -> None:
    order_id = int((call.data or "").split(":")[1])
    order = await repo.get_order(order_id)
    if not order:
        await call.answer("Заказ не найден", show_alert=True)
        return
    await edit_or_send(
        call,
        render_order_card(order, for_admin=True),
        reply_markup=admin_order_detail_kb(order),
    )
    await call.answer()


@router.callback_query(F.data.startswith("adm_ord_take:"))
async def cb_adm_order_take(call: CallbackQuery, repo: Repository, bot: Bot) -> None:
    order_id = int((call.data or "").split(":")[1])
    taken, order = await repo.take_order(order_id, call.from_user.id)
    if not order:
        await call.answer("Заказ не найден", show_alert=True)
        return
    if not taken:
        await call.answer(
            f"Заказ уже взял другой админ (ID: {order.admin_id})", show_alert=True
        )
        await edit_or_send(
            call, render_order_card(order, for_admin=True), reply_markup=admin_order_detail_kb(order)
        )
        return

    admin_name = call.from_user.full_name or str(call.from_user.id)
    await update_admin_messages_order_taken(bot, order, admin_name)
    await notify_customer_status_change(bot, order, OrderStatus.ACCEPTED)
    await edit_or_send(
        call, render_order_card(order, for_admin=True), reply_markup=admin_order_detail_kb(order)
    )
    await call.answer("Вы взяли заказ в работу!")


@router.callback_query(F.data.startswith("adm_ord_st:"))
async def cb_adm_order_status(call: CallbackQuery, repo: Repository, bot: Bot) -> None:
    parts = (call.data or "").split(":")
    order_id = int(parts[1])
    new_status = parts[2]

    mark_paid = new_status == OrderStatus.COMPLETED
    try:
        order = await repo.update_order_status(order_id, new_status, mark_paid=mark_paid)
    except ValueError as exc:
        await call.answer(str(exc), show_alert=True)
        return
    if not order:
        await call.answer("Заказ не найден", show_alert=True)
        return

    await notify_customer_status_change(bot, order, new_status)
    if repo.last_referral_reward:
        await notify_referrer_reward(bot, repo.last_referral_reward)
    await edit_or_send(
        call, render_order_card(order, for_admin=True), reply_markup=admin_order_detail_kb(order)
    )
    await call.answer("Статус обновлён, клиент уведомлён")


@router.callback_query(F.data.startswith("adm_ord_oos:"))
async def cb_adm_order_oos_menu(call: CallbackQuery, repo: Repository) -> None:
    order_id = int((call.data or "").split(":")[1])
    order = await repo.get_order(order_id)
    if not order:
        await call.answer("Заказ не найден", show_alert=True)
        return
    await edit_or_send(
        call,
        f"⚠️ <b>Отметка «нет в наличии» — заказ №{escape(order.number)}</b>\n"
        f"Нажмите на позицию, чтобы переключить её наличие. Итого: <b>{fmt_price(order.total_amount)}</b>",
        reply_markup=admin_order_oos_kb(order),
    )
    await call.answer()


@router.callback_query(F.data.startswith("adm_ord_oos_t:"))
async def cb_adm_order_oos_toggle(call: CallbackQuery, repo: Repository) -> None:
    parts = (call.data or "").split(":")
    order_id, item_id = int(parts[1]), int(parts[2])
    order = await repo.toggle_order_item_out_of_stock(order_id, item_id)
    if not order:
        await call.answer("Не найдено", show_alert=True)
        return
    await edit_or_send(
        call,
        f"⚠️ <b>Отметка «нет в наличии» — заказ №{escape(order.number)}</b>\n"
        f"Нажмите на позицию, чтобы переключить её наличие. Итого: <b>{fmt_price(order.total_amount)}</b>",
        reply_markup=admin_order_oos_kb(order),
    )
    await call.answer("Сумма пересчитана")


@router.callback_query(F.data.startswith("adm_ord_metro:"))
async def cb_adm_order_change_metro(call: CallbackQuery, state: FSMContext) -> None:
    order_id = int((call.data or "").split(":")[1])
    await state.set_state(AdminOrderState.change_metro)
    await state.update_data(order_id=order_id)
    await edit_or_send(
        call,
        "🚇 Введите станцию метро для встречи (доставка станет 0 ₽, клиент получит уведомление):",
        reply_markup=admin_back_kb(f"adm_ord:{order_id}"),
    )
    await call.answer()


@router.message(AdminOrderState.change_metro, F.text)
async def msg_adm_order_change_metro(
    message: Message, state: FSMContext, repo: Repository, bot: Bot
) -> None:
    data = await state.get_data()
    metro = (message.text or "").strip()
    order = await repo.change_order_delivery_to_metro(data["order_id"], metro)
    await state.clear()
    if order:
        if order.user:
            try:
                await bot.send_message(
                    order.user.telegram_id,
                    f"ℹ️ По заказу <b>№{escape(order.number)}</b> способ получения изменён на встречу у метро: "
                    f"<b>{escape(order.address_or_metro)}</b>.\n"
                    f"Доставка теперь 0 ₽, новая сумма: <b>{fmt_price(order.total_amount)}</b>.",
                )
            except Exception:
                pass
        await message.answer(
            f"✅ Способ получения обновлён!\n\n{render_order_card(order, for_admin=True)}",
            reply_markup=admin_order_detail_kb(order),
        )


@router.callback_query(F.data.startswith("adm_ord_cancel:"))
async def cb_adm_order_cancel(call: CallbackQuery, state: FSMContext) -> None:
    order_id = int((call.data or "").split(":")[1])
    await state.set_state(AdminOrderState.cancel_reason)
    await state.update_data(order_id=order_id)
    await edit_or_send(
        call,
        "❌ Введите причину отмены заказа (её увидит клиент):",
        reply_markup=admin_back_kb(f"adm_ord:{order_id}"),
    )
    await call.answer()


@router.message(AdminOrderState.cancel_reason, F.text)
async def msg_adm_order_cancel_reason(
    message: Message, state: FSMContext, repo: Repository, bot: Bot
) -> None:
    data = await state.get_data()
    reason = (message.text or "").strip()
    try:
        order = await repo.update_order_status(
            data["order_id"], OrderStatus.CANCELLED, cancel_reason=reason
        )
    except ValueError as exc:
        await state.clear()
        await message.answer(f"⚠️ {escape(str(exc))}", reply_markup=admin_back_kb("adm:orders"))
        return
    await state.clear()
    if order:
        await notify_customer_status_change(bot, order, OrderStatus.CANCELLED)
        await message.answer(
            f"❌ Заказ отменён.\n\n{render_order_card(order, for_admin=True)}",
            reply_markup=admin_order_detail_kb(order),
        )


# ---------------- Referrals, Settings & Stats ----------------


async def _render_admin_settings_view(target: CallbackQuery | Message, repo: Repository) -> None:
    enabled = await repo.is_orders_enabled()
    cost = await repo.get_delivery_cost()
    ref_enabled = await repo.is_referral_enabled()
    ref_pct = await repo.get_referral_percent()
    ref_max = await repo.get_referral_max_pay_percent()
    status = "✅ Включён" if enabled else "⏸ Приостановлен"
    ref_status = "✅ Включена" if ref_enabled else "⏸ Выключена"
    await edit_or_send(
        target,
        f"⚙️ <b>Настройки магазина</b>\n\n"
        f"Приём заказов: <b>{status}</b>\n"
        f"Доставка до дома: <b>{fmt_price(cost)}</b>\n"
        f"Реф. программа: <b>{ref_status}</b>\n"
        f"Реф. процент: <b>{fmt_percent(ref_pct)}</b>\n"
        f"Макс. оплата бонусами: <b>{fmt_percent(ref_max)}</b>",
        reply_markup=admin_settings_kb(
            enabled,
            cost,
            referral_enabled=ref_enabled,
            referral_percent=ref_pct,
            referral_max_pay_percent=ref_max,
        ),
    )


async def _render_admin_referrals_view(target: CallbackQuery | Message, repo: Repository) -> None:
    overview = await repo.get_admin_referral_overview(limit=10)
    st = overview["stats"]
    ref_enabled = overview["referral_enabled"]
    ref_pct = overview["referral_percent"]
    ref_max = overview["referral_max_pay_percent"]
    lines = [
        "🎁 <b>Реферальная система</b>\n",
        f"Статус: <b>{'✅ Включена' if ref_enabled else '⏸ Выключена'}</b>",
        f"Общий реф. процент: <b>{fmt_percent(ref_pct)}</b>",
        f"Макс. оплата заказа бонусами: <b>{fmt_percent(ref_max)}</b>\n",
        f"👥 Приглашено пользователей: <b>{st['total_referred_users']}</b>",
        f"📈 Всего начислено: <b>{fmt_price(st['total_earned'])}</b>",
        f"🛒 Списано в заказах: <b>{fmt_price(st['total_spent'])}</b>",
        f"💰 Активный баланс клиентов: <b>{fmt_price(st['total_active_balance'])}</b>",
    ]
    top = [r for r in overview["referrers"] if r["invited_count"] > 0 or r["custom_percent"] is not None][:8]
    if top:
        lines.append("\n<b>Топ партнёров / персональные ставки:</b>")
        for r in top:
            who = f"@{escape(r['username'])}" if r["username"] else escape(r["name"] or f"ID {r['telegram_id']}")
            custom_mark = " ★" if r["custom_percent"] is not None else ""
            lines.append(
                f"• {who} (<code>{r['telegram_id']}</code>) — {r['invited_count']} др. | "
                f"{fmt_percent(r['effective_percent'])}{custom_mark} | бал. {fmt_price(r['balance'])}"
            )
    await edit_or_send(
        target,
        "\n".join(lines),
        reply_markup=admin_referrals_kb(ref_enabled, ref_pct, ref_max),
    )


@router.callback_query(F.data == "adm:referrals")
async def cb_adm_referrals(call: CallbackQuery, state: FSMContext, repo: Repository) -> None:
    await state.clear()
    await _render_admin_referrals_view(call, repo)
    await call.answer()


@router.callback_query(F.data == "adm_ref:custom")
async def cb_adm_ref_custom(call: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AdminReferralState.set_user_target)
    await edit_or_send(
        call,
        "👤 <b>Персональный реферальный процент</b>\n\n"
        "Введите Telegram ID или @username пользователя:",
        reply_markup=admin_back_kb("adm:referrals"),
    )
    await call.answer()


@router.message(AdminReferralState.set_user_target, F.text)
async def msg_adm_ref_target(message: Message, state: FSMContext, repo: Repository) -> None:
    user = await repo.find_user_by_tg_or_username(message.text or "")
    if not user:
        await message.answer(
            "Пользователь не найден в базе. Попросите его сначала запустить бота (/start) и введите ID или @username ещё раз."
        )
        return
    eff = await repo.get_effective_referral_percent(user)
    who = f"@{escape(user.username)}" if user.username else escape(user.name or str(user.telegram_id))
    await state.update_data(ref_target_user_id=user.id)
    await state.set_state(AdminReferralState.set_user_percent)
    await message.answer(
        f"Пользователь: <b>{who}</b> (<code>{user.telegram_id}</code>)\n"
        f"Текущая ставка: <b>{fmt_percent(eff)}</b>\n\n"
        f"Введите персональный реф. процент от 0 до 50 (например, <code>10</code> или <code>7.5</code>), "
        f"либо отправьте <code>-</code>, чтобы сбросить на общий процент:",
        reply_markup=admin_back_kb("adm:referrals"),
    )


@router.message(AdminReferralState.set_user_percent, F.text)
async def msg_adm_ref_percent_user(message: Message, state: FSMContext, repo: Repository) -> None:
    raw = (message.text or "").strip()
    data = await state.get_data()
    user_id = int(data["ref_target_user_id"])

    if raw == "-":
        user = await repo.set_user_custom_referral_percent(user_id, None)
        await state.clear()
        if user:
            await message.answer("✅ Персональный процент сброшен на общий.")
        await _render_admin_referrals_view(message, repo)
        return

    try:
        val = float(raw.replace(",", ".").replace("%", ""))
    except ValueError:
        await message.answer("Введите число от 0 до 50 (или «-» для сброса).")
        return
    if val < 0 or val > 50:
        await message.answer("Допустимый диапазон реферального процента: от 0 до 50%.")
        return

    user = await repo.set_user_custom_referral_percent(user_id, val)
    await state.clear()
    if user:
        await message.answer(f"✅ Персональный реф. процент установлен: <b>{fmt_percent(val)}</b>")
    await _render_admin_referrals_view(message, repo)


@router.callback_query(F.data == "adm:settings")
async def cb_adm_settings(call: CallbackQuery, state: FSMContext, repo: Repository) -> None:
    await state.clear()
    await _render_admin_settings_view(call, repo)
    await call.answer()


@router.callback_query(F.data == "adm_set:toggle_orders")
async def cb_adm_toggle_orders(call: CallbackQuery, repo: Repository) -> None:
    enabled = await repo.is_orders_enabled()
    await repo.set_setting(SETTING_ORDERS_ENABLED, "0" if enabled else "1")
    await _render_admin_settings_view(call, repo)
    await call.answer("Обновлено")


@router.callback_query(F.data == "adm_set:toggle_ref")
async def cb_adm_toggle_ref(call: CallbackQuery, repo: Repository) -> None:
    enabled = await repo.is_referral_enabled()
    await repo.set_setting(SETTING_REFERRAL_ENABLED, "0" if enabled else "1")
    await _render_admin_referrals_view(call, repo)
    await call.answer("Реф. система обновлена")


@router.callback_query(F.data == "adm_set:ref_percent")
async def cb_adm_set_ref_percent(call: CallbackQuery, state: FSMContext, repo: Repository) -> None:
    cur = await repo.get_referral_percent()
    await state.set_state(AdminSettingsState.referral_percent)
    await edit_or_send(
        call,
        f"🎁 Текущий общий реферальный процент: <b>{fmt_percent(cur)}</b>.\n\n"
        f"Введите новый процент от 0 до 50 (например, <code>5</code>, <code>7.5</code> или <code>10</code>):",
        reply_markup=admin_back_kb("adm:referrals"),
    )
    await call.answer()


@router.message(AdminSettingsState.referral_percent, F.text)
async def msg_adm_set_ref_percent(message: Message, state: FSMContext, repo: Repository) -> None:
    raw = (message.text or "").strip().replace(",", ".").replace("%", "")
    try:
        val = float(raw)
    except ValueError:
        await message.answer("Введите корректное число (например, 5 или 7.5).")
        return
    if val < 0 or val > 50:
        await message.answer("Укажите процент в диапазоне от 0 до 50.")
        return
    saved = await repo.set_referral_percent(val)
    await state.clear()
    await message.answer(f"✅ Общий реферальный процент обновлён: <b>{fmt_percent(saved)}</b>")
    await _render_admin_referrals_view(message, repo)


@router.callback_query(F.data == "adm_set:ref_max_pay")
async def cb_adm_set_ref_max_pay(call: CallbackQuery, state: FSMContext, repo: Repository) -> None:
    cur = await repo.get_referral_max_pay_percent()
    await state.set_state(AdminSettingsState.referral_max_pay_percent)
    await edit_or_send(
        call,
        f"💳 Текущий лимит оплаты бонусами: <b>{fmt_percent(cur)}</b> от суммы товаров.\n\n"
        f"Введите новый лимит от 0 до 100 (например, <code>30</code>, <code>50</code> или <code>100</code>):",
        reply_markup=admin_back_kb("adm:referrals"),
    )
    await call.answer()


@router.message(AdminSettingsState.referral_max_pay_percent, F.text)
async def msg_adm_set_ref_max_pay(message: Message, state: FSMContext, repo: Repository) -> None:
    raw = (message.text or "").strip().replace(",", ".").replace("%", "")
    try:
        val = float(raw)
    except ValueError:
        await message.answer("Введите корректное число от 0 до 100.")
        return
    if val < 0 or val > 100:
        await message.answer("Укажите процент в диапазоне от 0 до 100.")
        return
    saved = await repo.set_referral_max_pay_percent(val)
    await state.clear()
    await message.answer(f"✅ Макс. оплата бонусами обновлена: <b>{fmt_percent(saved)}</b>")
    await _render_admin_referrals_view(message, repo)


@router.callback_query(F.data == "adm_set:delivery")
async def cb_adm_set_delivery(call: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AdminSettingsState.delivery_cost)
    await edit_or_send(
        call, "Введите новую стоимость доставки до дома в рублях (например, 99):", reply_markup=admin_back_kb("adm:settings")
    )
    await call.answer()


@router.message(AdminSettingsState.delivery_cost, F.text)
async def msg_adm_set_delivery(message: Message, state: FSMContext, repo: Repository) -> None:
    kopecks = parse_price_to_kopecks(message.text or "")
    if kopecks is None:
        await message.answer("Введите корректное число.")
        return
    await repo.set_setting(SETTING_DELIVERY_COST, str(kopecks))
    await state.clear()
    await message.answer(f"✅ Стоимость доставки обновлена: {fmt_price(kopecks)}")
    await _render_admin_settings_view(message, repo)


@router.callback_query(F.data == "adm_set:welcome")
async def cb_adm_set_welcome(call: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AdminSettingsState.welcome_text)
    await edit_or_send(
        call, "Введите новый текст приветствия (поддерживается HTML):", reply_markup=admin_back_kb("adm:settings")
    )
    await call.answer()


@router.message(AdminSettingsState.welcome_text, F.text)
async def msg_adm_set_welcome(message: Message, state: FSMContext, repo: Repository) -> None:
    new_text = message.text or ""
    try:
        await message.answer(f"Предпросмотр:\n\n{new_text}")
    except TelegramBadRequest:
        await message.answer("⚠️ Ошибка в HTML-разметке! Проверьте закрывающие теги и отправьте текст снова.")
        return
    await repo.set_setting(SETTING_WELCOME_TEXT, new_text)
    await state.clear()
    await message.answer("✅ Текст приветствия обновлён!")
    await _render_admin_settings_view(message, repo)


@router.callback_query(F.data == "adm_set:help")
async def cb_adm_set_help(call: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AdminSettingsState.help_text)
    await edit_or_send(
        call, "Введите новый текст раздела «Помощь» (поддерживается HTML):", reply_markup=admin_back_kb("adm:settings")
    )
    await call.answer()


@router.message(AdminSettingsState.help_text, F.text)
async def msg_adm_set_help(message: Message, state: FSMContext, repo: Repository) -> None:
    new_text = message.text or ""
    try:
        await message.answer(f"Предпросмотр:\n\n{new_text}")
    except TelegramBadRequest:
        await message.answer("⚠️ Ошибка в HTML-разметке! Проверьте закрывающие теги и отправьте текст снова.")
        return
    await repo.set_setting(SETTING_HELP_TEXT, new_text)
    await state.clear()
    await message.answer("✅ Текст раздела «Помощь» обновлён!")
    await _render_admin_settings_view(message, repo)


@router.callback_query(F.data == "adm:stats")
async def cb_adm_stats(call: CallbackQuery, repo: Repository) -> None:
    stats = await repo.get_stats()
    t_cnt, t_sum, t_prof = stats["today"]
    w_cnt, w_sum, w_prof = stats["week"]
    m_cnt, m_sum, m_prof = stats["month"]
    text = (
        "📊 <b>Статистика (без учёта отменённых)</b>\n\n"
        f"• <b>Сегодня:</b> {t_cnt} заказ(ов) | выр. {fmt_price(t_sum)} | приб. <b>{fmt_price(t_prof)}</b>\n"
        f"• <b>За 7 дней:</b> {w_cnt} заказ(ов) | выр. {fmt_price(w_sum)} | приб. <b>{fmt_price(w_prof)}</b>\n"
        f"• <b>За 30 дней:</b> {m_cnt} заказ(ов) | выр. {fmt_price(m_sum)} | приб. <b>{fmt_price(m_prof)}</b>"
    )
    await edit_or_send(call, text, reply_markup=admin_back_kb("adm:menu"))
    await call.answer()
