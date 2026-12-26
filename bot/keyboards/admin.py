from __future__ import annotations

from typing import Sequence

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.db.models import (
    ORDER_STATUS_LABELS,
    Category,
    DeliveryType,
    Order,
    OrderStatus,
    Product,
)
from bot.utils.formatting import fmt_percent, fmt_price


def admin_menu_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="📦 Заказы", callback_data="adm:orders")
    b.button(text="🛒 Товары", callback_data="adm:products")
    b.button(text="📂 Категории", callback_data="adm:categories")
    b.button(text="🎁 Рефералы", callback_data="adm:referrals")
    b.button(text="⚙️ Настройки", callback_data="adm:settings")
    b.button(text="📊 Статистика", callback_data="adm:stats")
    b.button(text="🏠 В магазин", callback_data="menu:home")
    b.adjust(2, 2, 2, 1)
    return b.as_markup()


def admin_back_kb(cb: str = "adm:menu") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="⬅️ Назад", callback_data=cb)]]
    )


# ---------------- Categories ----------------


def admin_categories_kb(categories: Sequence[Category]) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for c in categories:
        icon = "✅" if c.is_active else "🙈"
        b.row(
            InlineKeyboardButton(
                text=f"{icon} [{c.sort_order}] {c.name}",
                callback_data=f"adm_cat:{c.id}",
            )
        )
    b.row(InlineKeyboardButton(text="➕ Добавить категорию", callback_data="adm_cat_add"))
    b.row(InlineKeyboardButton(text="⬅️ В админ-меню", callback_data="adm:menu"))
    return b.as_markup()


def admin_category_detail_kb(cat: Category) -> InlineKeyboardMarkup:
    toggle_text = "🙈 Скрыть" if cat.is_active else "👁 Показать"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✏️ Переименовать", callback_data=f"adm_cat_ren:{cat.id}")],
            [InlineKeyboardButton(text="🔢 Изменить порядок", callback_data=f"adm_cat_ord:{cat.id}")],
            [InlineKeyboardButton(text=toggle_text, callback_data=f"adm_cat_tog:{cat.id}")],
            [InlineKeyboardButton(text="⬅️ К категориям", callback_data="adm:categories")],
        ]
    )


# ---------------- Products ----------------


def admin_products_menu_kb(categories: Sequence[Category]) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text="➕ Добавить товар", callback_data="adm_prod_add"),
        InlineKeyboardButton(text="🔍 Поиск товара", callback_data="adm_prod_search"),
    )
    for c in categories:
        icon = "📂" if c.is_active else "🙈"
        b.button(text=f"{icon} {c.name}", callback_data=f"adm_pcat:{c.id}:0")
    b.adjust(2)
    b.row(InlineKeyboardButton(text="⬅️ В админ-меню", callback_data="adm:menu"))
    return b.as_markup()


def admin_products_list_kb(
    products: Sequence[Product], category_id: int, page: int, total_pages: int
) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for p in products:
        icon = "✅" if p.is_active else "🙈"
        b.row(
            InlineKeyboardButton(
                text=f"{icon} {p.name} ({fmt_price(p.our_price)})",
                callback_data=f"adm_prod:{p.id}",
            )
        )
    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="◀️", callback_data=f"adm_pcat:{category_id}:{page - 1}"))
    if total_pages > 1:
        nav.append(InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="noop"))
    if page + 1 < total_pages:
        nav.append(InlineKeyboardButton(text="▶️", callback_data=f"adm_pcat:{category_id}:{page + 1}"))
    if nav:
        b.row(*nav)
    b.row(InlineKeyboardButton(text="⬅️ К товарам", callback_data="adm:products"))
    return b.as_markup()


def admin_product_detail_kb(product: Product) -> InlineKeyboardMarkup:
    toggle_text = "🙈 Скрыть товар" if product.is_active else "👁 Показать товар"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✏️ Название", callback_data=f"adm_pedit:{product.id}:name"),
                InlineKeyboardButton(text="⚖️ Вес", callback_data=f"adm_pedit:{product.id}:weight"),
            ],
            [
                InlineKeyboardButton(text="💰 Цена ВВ", callback_data=f"adm_pedit:{product.id}:vv_price"),
                InlineKeyboardButton(text="🏷 Наша цена", callback_data=f"adm_pedit:{product.id}:our_price"),
            ],
            [
                InlineKeyboardButton(text="📝 Описание", callback_data=f"adm_pedit:{product.id}:description"),
                InlineKeyboardButton(text="🖼 Фото", callback_data=f"adm_pedit:{product.id}:photo"),
            ],
            [InlineKeyboardButton(text=toggle_text, callback_data=f"adm_ptog:{product.id}")],
            [InlineKeyboardButton(text="🗑 Удалить товар", callback_data=f"adm_pdel:{product.id}")],
            [InlineKeyboardButton(text="⬅️ К товарам", callback_data="adm:products")],
        ]
    )


def admin_choose_category_kb(categories: Sequence[Category]) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for c in categories:
        b.button(text=c.name, callback_data=f"adm_padd_cat:{c.id}")
    b.adjust(2)
    b.row(InlineKeyboardButton(text="❌ Отмена", callback_data="adm:products"))
    return b.as_markup()


# ---------------- Orders ----------------


def admin_orders_filter_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🆕 Новые", callback_data="adm_ords:new:0"),
                InlineKeyboardButton(text="👨‍🍳 В работе", callback_data="adm_ords:active:0"),
            ],
            [
                InlineKeyboardButton(text="✅ Завершённые", callback_data="adm_ords:completed:0"),
                InlineKeyboardButton(text="❌ Отменённые", callback_data="adm_ords:cancelled:0"),
            ],
            [InlineKeyboardButton(text="⬅️ В админ-меню", callback_data="adm:menu")],
        ]
    )


def admin_orders_list_kb(
    orders: Sequence[Order], filter_key: str, page: int, total_pages: int
) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for o in orders:
        st = ORDER_STATUS_LABELS.get(o.status, o.status)
        b.row(
            InlineKeyboardButton(
                text=f"№{o.number} • {fmt_price(o.total_amount)} • {st}",
                callback_data=f"adm_ord:{o.id}",
            )
        )
    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="◀️", callback_data=f"adm_ords:{filter_key}:{page - 1}"))
    if total_pages > 1:
        nav.append(InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="noop"))
    if page + 1 < total_pages:
        nav.append(InlineKeyboardButton(text="▶️", callback_data=f"adm_ords:{filter_key}:{page + 1}"))
    if nav:
        b.row(*nav)
    b.row(InlineKeyboardButton(text="⬅️ Фильтры заказов", callback_data="adm:orders"))
    return b.as_markup()


def admin_order_detail_kb(order: Order) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()

    if order.status == OrderStatus.NEW:
        b.row(InlineKeyboardButton(text="✋ Взять в работу", callback_data=f"adm_ord_take:{order.id}"))
    elif order.status == OrderStatus.ACCEPTED:
        b.row(InlineKeyboardButton(text="🛍 Отметить «Выкуплен»", callback_data=f"adm_ord_st:{order.id}:purchased"))
    elif order.status == OrderStatus.PURCHASED:
        b.row(InlineKeyboardButton(text="🚚 Отметить «В пути»", callback_data=f"adm_ord_st:{order.id}:in_delivery"))
    elif order.status == OrderStatus.IN_DELIVERY:
        b.row(InlineKeyboardButton(text="✅ Отметить «Выполнен» (оплачен)", callback_data=f"adm_ord_st:{order.id}:completed"))

    if order.status in (OrderStatus.NEW, OrderStatus.ACCEPTED):
        b.row(InlineKeyboardButton(text="⚠️ Нет в наличии (пересчёт)", callback_data=f"adm_ord_oos:{order.id}"))
        if order.delivery_type == DeliveryType.HOME:
            b.row(InlineKeyboardButton(text="🚇 Сменить доставку: дом → метро", callback_data=f"adm_ord_metro:{order.id}"))
        b.row(InlineKeyboardButton(text="❌ Отменить заказ", callback_data=f"adm_ord_cancel:{order.id}"))

    if order.user and order.user.username:
        b.row(
            InlineKeyboardButton(
                text="💬 Написать клиенту",
                url=f"https://t.me/{order.user.username}",
            )
        )
    b.row(InlineKeyboardButton(text="⬅️ К заказам", callback_data="adm:orders"))
    return b.as_markup()


def admin_order_oos_kb(order: Order) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for item in order.items:
        icon = "❌ Нет" if item.out_of_stock else "✅ Есть"
        b.row(
            InlineKeyboardButton(
                text=f"{icon} | {item.product_name} × {item.quantity}",
                callback_data=f"adm_ord_oos_t:{order.id}:{item.id}",
            )
        )
    b.row(InlineKeyboardButton(text="⬅️ Назад к заказу", callback_data=f"adm_ord:{order.id}"))
    return b.as_markup()


# ---------------- Settings & Referrals ----------------


def admin_settings_kb(
    orders_enabled: bool,
    delivery_cost: int,
    *,
    referral_enabled: bool = True,
    referral_percent: float = 5.0,
    referral_max_pay_percent: float = 50.0,
) -> InlineKeyboardMarkup:
    toggle = "⏸ Выключить приём заказов" if orders_enabled else "▶️ Включить приём заказов"
    ref_toggle = "⏸ Выключить реф. систему" if referral_enabled else "▶️ Включить реф. систему"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"🚚 Стоимость доставки ({fmt_price(delivery_cost)})", callback_data="adm_set:delivery")],
            [InlineKeyboardButton(text=f"🎁 Реф. процент ({fmt_percent(referral_percent)})", callback_data="adm_set:ref_percent")],
            [InlineKeyboardButton(text=f"💳 Макс. оплата бонусами ({fmt_percent(referral_max_pay_percent)})", callback_data="adm_set:ref_max_pay")],
            [InlineKeyboardButton(text=ref_toggle, callback_data="adm_set:toggle_ref")],
            [InlineKeyboardButton(text="👋 Текст приветствия", callback_data="adm_set:welcome")],
            [InlineKeyboardButton(text="ℹ️ Текст раздела «Помощь»", callback_data="adm_set:help")],
            [InlineKeyboardButton(text=toggle, callback_data="adm_set:toggle_orders")],
            [InlineKeyboardButton(text="⬅️ В админ-меню", callback_data="adm:menu")],
        ]
    )


def admin_referrals_kb(
    referral_enabled: bool,
    referral_percent: float,
    referral_max_pay_percent: float,
) -> InlineKeyboardMarkup:
    ref_toggle = "⏸ Выключить реф. систему" if referral_enabled else "▶️ Включить реф. систему"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"✏️ Изменить реф. процент ({fmt_percent(referral_percent)})", callback_data="adm_set:ref_percent")],
            [InlineKeyboardButton(text=f"💳 Макс. оплата бонусами ({fmt_percent(referral_max_pay_percent)})", callback_data="adm_set:ref_max_pay")],
            [InlineKeyboardButton(text="👤 Персональный % партнёру", callback_data="adm_ref:custom")],
            [InlineKeyboardButton(text=ref_toggle, callback_data="adm_set:toggle_ref")],
            [InlineKeyboardButton(text="⬅️ В админ-меню", callback_data="adm:menu")],
        ]
    )
