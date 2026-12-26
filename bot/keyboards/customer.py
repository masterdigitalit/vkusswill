from __future__ import annotations

from typing import Optional, Sequence
from urllib.parse import quote

from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    WebAppInfo,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.db.models import (
    ORDER_STATUS_LABELS,
    CartItem,
    Category,
    Order,
    OrderStatus,
    Product,
)
from bot.utils.formatting import fmt_price

POPULAR_METRO_STATIONS = [
    "Охотный Ряд",
    "Тверская",
    "Киевская",
    "Курская",
    "Павелецкая",
    "Белорусская",
    "Парк Культуры",
    "ВДНХ",
]


def main_menu_kb(is_admin: bool = False, webapp_url: str = "") -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    if webapp_url:
        b.row(
            InlineKeyboardButton(
                text="🚀 Открыть магазин (Mini App)",
                web_app=WebAppInfo(url=webapp_url),
            )
        )
    b.button(text="🛍 Каталог", callback_data="menu:catalog")
    b.button(text="🔍 Поиск", callback_data="menu:search")
    b.button(text="🛒 Корзина", callback_data="menu:cart")
    b.button(text="📦 Мои заказы", callback_data="menu:orders")
    b.button(text="🎁 Рефералы", callback_data="menu:referral")
    b.button(text="ℹ️ Помощь", callback_data="menu:help")
    if is_admin:
        b.button(text="⚙️ Админ-панель", callback_data="adm:menu")
    b.adjust(1, 2, 2, 2, 1) if webapp_url else b.adjust(2, 2, 2, 1)
    return b.as_markup()


def referral_kb(referral_link: Optional[str] = None) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if referral_link:
        share_text = "Свежие продукты со скидкой 50% по Москве! Переходи по моей ссылке:"
        share_url = f"https://t.me/share/url?url={quote(referral_link, safe='')}&text={quote(share_text, safe='')}"
        rows.append([InlineKeyboardButton(text="📤 Поделиться ссылкой", url=share_url)])
    rows.append([InlineKeyboardButton(text="⬅️ Главное меню", callback_data="menu:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def categories_kb(categories: Sequence[Category]) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for cat in categories:
        b.button(text=cat.name, callback_data=f"cat:{cat.id}:0")
    b.adjust(2)
    b.row(InlineKeyboardButton(text="⬅️ Главное меню", callback_data="menu:home"))
    return b.as_markup()


def products_page_kb(
    products: Sequence[Product],
    category_id: int,
    page: int,
    total_pages: int,
) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for p in products:
        label = f"{p.name} — {fmt_price(p.our_price)}"
        b.row(InlineKeyboardButton(text=label, callback_data=f"prod:{p.id}:{category_id}:{page}"))

    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="◀️ Назад", callback_data=f"cat:{category_id}:{page - 1}"))
    if total_pages > 1:
        nav.append(InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="noop"))
    if page + 1 < total_pages:
        nav.append(InlineKeyboardButton(text="Вперёд ▶️", callback_data=f"cat:{category_id}:{page + 1}"))
    if nav:
        b.row(*nav)

    b.row(
        InlineKeyboardButton(text="⬅️ Категории", callback_data="menu:catalog"),
        InlineKeyboardButton(text="🛒 Корзина", callback_data="menu:cart"),
    )
    return b.as_markup()


def product_card_kb(
    product_id: int,
    cart_qty: int,
    category_id: int,
    page: int,
) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    if cart_qty > 0:
        b.row(
            InlineKeyboardButton(text="➖", callback_data=f"cart_adj:{product_id}:-1:{category_id}:{page}"),
            InlineKeyboardButton(text=f"🛒 {cart_qty} шт.", callback_data="menu:cart"),
            InlineKeyboardButton(text="➕", callback_data=f"cart_adj:{product_id}:1:{category_id}:{page}"),
        )
    else:
        b.row(
            InlineKeyboardButton(
                text="🛒 В корзину", callback_data=f"cart_adj:{product_id}:1:{category_id}:{page}"
            )
        )
    back_cb = f"cat:{category_id}:{page}" if category_id > 0 else "menu:catalog"
    b.row(
        InlineKeyboardButton(text="⬅️ К товарам", callback_data=back_cb),
        InlineKeyboardButton(text="🛒 Корзина", callback_data="menu:cart"),
    )
    return b.as_markup()


def search_results_kb(products: Sequence[Product]) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for p in products:
        b.row(
            InlineKeyboardButton(
                text=f"{p.name} — {fmt_price(p.our_price)}",
                callback_data=f"prod:{p.id}:0:0",
            )
        )
    b.row(
        InlineKeyboardButton(text="🔍 Новый поиск", callback_data="menu:search"),
        InlineKeyboardButton(text="🛍 В каталог", callback_data="menu:catalog"),
    )
    b.row(InlineKeyboardButton(text="⬅️ Главное меню", callback_data="menu:home"))
    return b.as_markup()


def cart_kb(items: Sequence[CartItem]) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for item in items:
        p = item.product
        short_name = p.name if len(p.name) <= 22 else p.name[:21] + "…"
        b.row(
            InlineKeyboardButton(text="➖", callback_data=f"cart_item:{p.id}:-1"),
            InlineKeyboardButton(text=f"{short_name} ({item.quantity})", callback_data=f"prod:{p.id}:0:0"),
            InlineKeyboardButton(text="➕", callback_data=f"cart_item:{p.id}:1"),
            InlineKeyboardButton(text="🗑", callback_data=f"cart_del:{p.id}"),
        )
    if items:
        b.row(InlineKeyboardButton(text="✅ Оформить заказ", callback_data="checkout:start"))
        b.row(
            InlineKeyboardButton(text="🧹 Очистить корзину", callback_data="cart:clear"),
            InlineKeyboardButton(text="🛍 В каталог", callback_data="menu:catalog"),
        )
    else:
        b.row(InlineKeyboardButton(text="🛍 Перейти в каталог", callback_data="menu:catalog"))
    b.row(InlineKeyboardButton(text="⬅️ Главное меню", callback_data="menu:home"))
    return b.as_markup()


def user_orders_kb(orders: Sequence[Order]) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for o in orders:
        st = ORDER_STATUS_LABELS.get(o.status, o.status)
        b.row(
            InlineKeyboardButton(
                text=f"№{o.number} • {fmt_price(o.total_amount)} • {st}",
                callback_data=f"myorder:{o.id}",
            )
        )
    b.row(InlineKeyboardButton(text="⬅️ Главное меню", callback_data="menu:home"))
    return b.as_markup()


def user_order_detail_kb(order: Order) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    if order.status == OrderStatus.NEW:
        b.row(
            InlineKeyboardButton(
                text="❌ Отменить заказ", callback_data=f"myorder_cancel:{order.id}"
            )
        )
    b.row(InlineKeyboardButton(text="⬅️ К моим заказам", callback_data="menu:orders"))
    return b.as_markup()


def back_home_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="⬅️ Главное меню", callback_data="menu:home")]]
    )


def share_contact_reply_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="📱 Поделиться контактом", request_contact=True)]],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def checkout_back_kb(step: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="⬅️ Назад", callback_data=f"co_back:{step}"),
                InlineKeyboardButton(text="❌ Отмена", callback_data="co_cancel"),
            ]
        ]
    )


def checkout_delivery_kb(delivery_cost: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🚇 Встреча у метро / магазина (0 ₽)",
                    callback_data="co_del:metro",
                )
            ],
            [
                InlineKeyboardButton(
                    text=f"🏠 Доставка до дома ({fmt_price(delivery_cost)})",
                    callback_data="co_del:home",
                )
            ],
            [
                InlineKeyboardButton(text="⬅️ Назад", callback_data="co_back:delivery_type"),
                InlineKeyboardButton(text="❌ Отмена", callback_data="co_cancel"),
            ],
        ]
    )


def checkout_metro_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for st in POPULAR_METRO_STATIONS:
        b.button(text=f"🚇 {st}", callback_data=f"co_metro:{st}")
    b.adjust(2)
    b.row(
        InlineKeyboardButton(text="⬅️ Назад", callback_data="co_back:address_or_metro"),
        InlineKeyboardButton(text="❌ Отмена", callback_data="co_cancel"),
    )
    return b.as_markup()


def checkout_comment_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⏭ Пропустить", callback_data="co_skip_comment")],
            [
                InlineKeyboardButton(text="⬅️ Назад", callback_data="co_back:comment"),
                InlineKeyboardButton(text="❌ Отмена", callback_data="co_cancel"),
            ],
        ]
    )


def checkout_payment_kb(online_enabled: bool) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if online_enabled:
        rows.append(
            [InlineKeyboardButton(text="💳 Онлайн в боте (ЮKassa)", callback_data="co_pay:online")]
        )
    rows.append(
        [InlineKeyboardButton(text="💵 Наличными при получении", callback_data="co_pay:cash")]
    )
    rows.append(
        [
            InlineKeyboardButton(text="⬅️ Назад", callback_data="co_back:payment_method"),
            InlineKeyboardButton(text="❌ Отмена", callback_data="co_cancel"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def checkout_confirm_kb(
    privacy_url: str,
    *,
    available_bonus: int = 0,
    use_bonus: bool = False,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if available_bonus > 0:
        bonus_label = (
            f"✅ Бонусы применены (−{fmt_price(available_bonus)}) — отменить"
            if use_bonus
            else f"🎁 Списать бонусы (−{fmt_price(available_bonus)})"
        )
        rows.append([InlineKeyboardButton(text=bonus_label, callback_data="co_toggle_bonus")])
    rows.extend(
        [
            [InlineKeyboardButton(text="✅ Подтвердить заказ", callback_data="co_confirm")],
            [InlineKeyboardButton(text="📄 Политика ПДн (152-ФЗ)", url=privacy_url)],
            [
                InlineKeyboardButton(text="⬅️ Назад", callback_data="co_back:confirm"),
                InlineKeyboardButton(text="❌ Отмена", callback_data="co_cancel"),
            ],
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)
