from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Sequence

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from bot.db.models import (
    CartItem,
    Category,
    DeliveryType,
    Order,
    OrderAdminMessage,
    OrderItem,
    OrderStatus,
    PaymentMethod,
    PaymentStatus,
    Product,
    Setting,
    User,
)

# Default settings keys
SETTING_DELIVERY_COST = "delivery_cost"  # in kopecks, default 9900 (99 RUB)
SETTING_WELCOME_TEXT = "welcome_text"
SETTING_HELP_TEXT = "help_text"
SETTING_ORDERS_ENABLED = "orders_enabled"  # "1" or "0"
SETTING_TAX_RATE = "tax_rate"  # percentage, e.g. "4.0"
SETTING_YOOKASSA_FEES = "yookassa_fees"  # JSON dict: payment_type -> percentage

DEFAULT_YOOKASSA_FEES: dict[str, float] = {
    "bank_card": 3.5,
    "sbp": 0.7,
    "yoo_money": 3.5,
    "sberbank": 3.5,
    "tinkoff_bank": 3.5,
    "default": 3.5,
}

DEFAULT_SETTINGS: dict[str, str] = {
    SETTING_DELIVERY_COST: "9900",
    SETTING_WELCOME_TEXT: (
        "👋 Добро пожаловать в мини-магазин свежих продуктов со скидкой <b>50%</b>!\n\n"
        "• Работаем по Москве\n"
        "• Продукты под заказ: вы оформляете корзину — мы выкупаем и привозим\n"
        "• Встреча у метро — <b>0 ₽</b>, доставка до дома — от <b>99 ₽</b>\n\n"
        "Выберите нужный раздел в меню ниже 👇"
    ),
    SETTING_HELP_TEXT: (
        "ℹ️ <b>Как работает магазин</b>\n\n"
        "1. Выбираете продукты в каталоге или через поиск и добавляете в корзину.\n"
        "2. Оформляете заказ — выбираете встречу у метро (0 ₽) или доставку до дома.\n"
        "3. Наш менеджер берет заказ в работу, выкупает свежие продукты и привозит в удобное время.\n"
        "4. Если какой-то позиции не оказалось в магазине — сумма заказа пересчитывается.\n\n"
        "⏱ Сроки доставки уточняются при подтверждении заказа."
    ),
    SETTING_ORDERS_ENABLED: "1",
    SETTING_TAX_RATE: "4.0",
    SETTING_YOOKASSA_FEES: json.dumps(DEFAULT_YOOKASSA_FEES, ensure_ascii=False),
}


class Repository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # ---------------- Settings ----------------

    async def ensure_default_settings(self) -> None:
        for key, value in DEFAULT_SETTINGS.items():
            existing = await self.session.get(Setting, key)
            if existing is None:
                self.session.add(Setting(key=key, value=value))
        await self.session.commit()

    async def get_setting(self, key: str) -> str:
        rec = await self.session.get(Setting, key)
        if rec is not None:
            return rec.value
        return DEFAULT_SETTINGS.get(key, "")

    async def set_setting(self, key: str, value: str) -> None:
        rec = await self.session.get(Setting, key)
        if rec is None:
            self.session.add(Setting(key=key, value=value))
        else:
            rec.value = value
        await self.session.commit()

    async def get_delivery_cost(self) -> int:
        raw = await self.get_setting(SETTING_DELIVERY_COST)
        try:
            return max(0, int(raw))
        except ValueError:
            return 9900

    async def is_orders_enabled(self) -> bool:
        return (await self.get_setting(SETTING_ORDERS_ENABLED)) == "1"

    async def get_tax_rate(self) -> float:
        raw = await self.get_setting(SETTING_TAX_RATE)
        try:
            return max(0.0, float(raw.replace(",", ".")))
        except ValueError:
            return 4.0

    async def get_yookassa_fees(self) -> dict[str, float]:
        raw = await self.get_setting(SETTING_YOOKASSA_FEES)
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return {str(k): max(0.0, float(v)) for k, v in parsed.items()}
        except (ValueError, TypeError):
            pass
        return dict(DEFAULT_YOOKASSA_FEES)

    async def set_yookassa_fees(self, fees: dict[str, float]) -> None:
        cleaned = {str(k): max(0.0, float(v)) for k, v in fees.items()}
        await self.set_setting(SETTING_YOOKASSA_FEES, json.dumps(cleaned, ensure_ascii=False))

    # ---------------- Users ----------------

    async def get_or_create_user(
        self,
        telegram_id: int,
        username: Optional[str] = None,
        name: Optional[str] = None,
    ) -> User:
        result = await self.session.execute(
            select(User).where(User.telegram_id == telegram_id)
        )
        user = result.scalar_one_or_none()
        if user is None:
            user = User(telegram_id=telegram_id, username=username, name=name)
            self.session.add(user)
            await self.session.commit()
            await self.session.refresh(user)
        else:
            changed = False
            if username is not None and user.username != username:
                user.username = username
                changed = True
            if name and not user.name:
                user.name = name
                changed = True
            if changed:
                await self.session.commit()
        return user

    async def update_user_contact(
        self, telegram_id: int, name: Optional[str] = None, phone: Optional[str] = None
    ) -> None:
        result = await self.session.execute(
            select(User).where(User.telegram_id == telegram_id)
        )
        user = result.scalar_one_or_none()
        if user is None:
            return
        if name is not None:
            user.name = name
        if phone is not None:
            user.phone = phone
        await self.session.commit()

    # ---------------- Categories ----------------

    async def list_categories(self, only_active: bool = True) -> Sequence[Category]:
        stmt = select(Category).order_by(Category.sort_order.asc(), Category.id.asc())
        if only_active:
            stmt = stmt.where(Category.is_active.is_(True))
        result = await self.session.execute(stmt)
        return result.scalars().all()

    async def get_category(self, category_id: int) -> Optional[Category]:
        return await self.session.get(Category, category_id)

    async def create_category(self, name: str, sort_order: Optional[int] = None) -> Category:
        if sort_order is None:
            max_order = await self.session.scalar(select(func.coalesce(func.max(Category.sort_order), 0)))
            sort_order = int(max_order or 0) + 10
        cat = Category(name=name.strip(), sort_order=sort_order, is_active=True)
        self.session.add(cat)
        await self.session.commit()
        await self.session.refresh(cat)
        return cat

    async def update_category(
        self,
        category_id: int,
        *,
        name: Optional[str] = None,
        sort_order: Optional[int] = None,
        is_active: Optional[bool] = None,
        image_url: Optional[str] = None,
    ) -> Optional[Category]:
        cat = await self.session.get(Category, category_id)
        if cat is None:
            return None
        if name is not None:
            cat.name = name.strip()
        if sort_order is not None:
            cat.sort_order = sort_order
        if is_active is not None:
            cat.is_active = is_active
        if image_url is not None:
            # Empty string removes the picture
            cat.image_url = image_url.strip() or None
        await self.session.commit()
        await self.session.refresh(cat)
        return cat

    # ---------------- Products ----------------

    async def list_products_by_category(
        self,
        category_id: int,
        *,
        only_active: bool = True,
        offset: int = 0,
        limit: int = 6,
    ) -> tuple[Sequence[Product], int]:
        base = select(Product).where(Product.category_id == category_id)
        count_stmt = select(func.count(Product.id)).where(Product.category_id == category_id)
        if only_active:
            base = base.where(Product.is_active.is_(True))
            count_stmt = count_stmt.where(Product.is_active.is_(True))

        total = int((await self.session.scalar(count_stmt)) or 0)
        stmt = base.order_by(Product.id.desc()).offset(offset).limit(limit)
        items = (await self.session.execute(stmt)).scalars().all()
        return items, total

    async def search_products(
        self, query: str, *, only_active: bool = True, limit: int = 20
    ) -> Sequence[Product]:
        q = query.strip().casefold()
        if not q:
            return []
        stmt = select(Product).order_by(Product.name.asc())
        if only_active:
            stmt = stmt.where(Product.is_active.is_(True))
        all_products = (await self.session.execute(stmt)).scalars().all()
        return [p for p in all_products if q in p.name.casefold()][:limit]

    async def get_product(self, product_id: int) -> Optional[Product]:
        result = await self.session.execute(
            select(Product)
            .options(selectinload(Product.category))
            .where(Product.id == product_id)
        )
        return result.scalar_one_or_none()

    async def create_product(
        self,
        *,
        category_id: int,
        name: str,
        weight: str,
        vv_price: int,
        our_price: int,
        description: Optional[str] = None,
        photo_file_id: Optional[str] = None,
        image_url: Optional[str] = None,
    ) -> Product:
        product = Product(
            category_id=category_id,
            name=name.strip(),
            weight=weight.strip(),
            vv_price=vv_price,
            our_price=our_price,
            description=description.strip() if description else None,
            photo_file_id=photo_file_id,
            image_url=image_url.strip() if image_url else None,
            is_active=True,
        )
        self.session.add(product)
        await self.session.commit()
        await self.session.refresh(product)
        return product

    async def update_product(self, product_id: int, **fields: object) -> Optional[Product]:
        product = await self.session.get(Product, product_id)
        if product is None:
            return None
        for k, v in fields.items():
            if hasattr(product, k):
                setattr(product, k, v)
        await self.session.commit()
        await self.session.refresh(product)
        return product

    async def delete_product(self, product_id: int) -> bool:
        product = await self.session.get(Product, product_id)
        if product is None:
            return False
        await self.session.delete(product)
        await self.session.commit()
        return True

    # ---------------- Cart ----------------

    async def get_cart_items(self, user_id: int) -> List[CartItem]:
        stmt = (
            select(CartItem)
            .options(selectinload(CartItem.product))
            .where(CartItem.user_id == user_id)
            .order_by(CartItem.id.asc())
        )
        items = list((await self.session.execute(stmt)).scalars().all())
        # Filter out hidden/inactive products automatically
        return [i for i in items if i.product and i.product.is_active]

    async def get_cart_item_qty(self, user_id: int, product_id: int) -> int:
        qty = await self.session.scalar(
            select(CartItem.quantity).where(
                CartItem.user_id == user_id, CartItem.product_id == product_id
            )
        )
        return int(qty or 0)

    async def set_cart_item_qty(self, user_id: int, product_id: int, delta: int) -> int:
        result = await self.session.execute(
            select(CartItem).where(
                CartItem.user_id == user_id, CartItem.product_id == product_id
            )
        )
        item = result.scalar_one_or_none()
        if item is None:
            if delta <= 0:
                return 0
            item = CartItem(user_id=user_id, product_id=product_id, quantity=delta)
            self.session.add(item)
            await self.session.commit()
            return item.quantity

        new_qty = item.quantity + delta
        if new_qty <= 0:
            await self.session.delete(item)
            await self.session.commit()
            return 0
        item.quantity = new_qty
        await self.session.commit()
        return new_qty

    async def remove_cart_item(self, user_id: int, product_id: int) -> None:
        await self.session.execute(
            delete(CartItem).where(
                CartItem.user_id == user_id, CartItem.product_id == product_id
            )
        )
        await self.session.commit()

    async def clear_cart(self, user_id: int) -> None:
        await self.session.execute(delete(CartItem).where(CartItem.user_id == user_id))
        await self.session.commit()

    # ---------------- Orders ----------------

    async def create_order_from_cart(
        self,
        *,
        user: User,
        customer_name: str,
        customer_phone: str,
        delivery_type: str,
        address_or_metro: str,
        preferred_time: str,
        comment: Optional[str],
        payment_method: str,
        payment_status: str = PaymentStatus.PENDING,
        yookassa_payment_id: Optional[str] = None,
    ) -> Optional[Order]:
        cart_items = await self.get_cart_items(user.id)
        if not cart_items:
            return None

        items_total = sum(ci.product.our_price * ci.quantity for ci in cart_items)
        delivery_cost = (
            await self.get_delivery_cost() if delivery_type == DeliveryType.HOME else 0
        )
        total_amount = items_total + delivery_cost

        # Generate readable sequential order number
        max_id = await self.session.scalar(select(func.coalesce(func.max(Order.id), 0)))
        order_number = f"VV-{int(max_id or 0) + 1001}"

        order = Order(
            number=order_number,
            user_id=user.id,
            status=OrderStatus.NEW,
            customer_name=customer_name,
            customer_phone=customer_phone,
            delivery_type=delivery_type,
            address_or_metro=address_or_metro,
            preferred_time=preferred_time,
            comment=comment,
            payment_method=payment_method,
            payment_status=payment_status,
            items_total=items_total,
            delivery_cost=delivery_cost,
            total_amount=total_amount,
            yookassa_payment_id=yookassa_payment_id,
        )
        self.session.add(order)
        await self.session.flush()

        for ci in cart_items:
            self.session.add(
                OrderItem(
                    order_id=order.id,
                    product_id=ci.product_id,
                    product_name=ci.product.name,
                    price=ci.product.our_price,
                    quantity=ci.quantity,
                    out_of_stock=False,
                )
            )

        await self.session.execute(delete(CartItem).where(CartItem.user_id == user.id))
        await self.session.commit()
        return await self.get_order(order.id)

    async def get_order(self, order_id: int) -> Optional[Order]:
        stmt = (
            select(Order)
            .options(
                selectinload(Order.items),
                selectinload(Order.user),
                selectinload(Order.admin_messages),
            )
            .where(Order.id == order_id)
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def list_user_orders(self, user_id: int, limit: int = 15) -> Sequence[Order]:
        stmt = (
            select(Order)
            .options(selectinload(Order.items))
            .where(Order.user_id == user_id)
            .order_by(Order.created_at.desc())
            .limit(limit)
        )
        return (await self.session.execute(stmt)).scalars().all()

    async def list_orders_by_filter(
        self, filter_key: str, *, offset: int = 0, limit: int = 10
    ) -> tuple[Sequence[Order], int]:
        if filter_key == "new":
            statuses = [OrderStatus.NEW]
        elif filter_key == "active":
            statuses = [OrderStatus.ACCEPTED, OrderStatus.PURCHASED, OrderStatus.IN_DELIVERY]
        elif filter_key == "completed":
            statuses = [OrderStatus.COMPLETED]
        elif filter_key == "cancelled":
            statuses = [OrderStatus.CANCELLED]
        else:
            statuses = list(OrderStatus)

        cond = Order.status.in_(statuses)
        total = int((await self.session.scalar(select(func.count(Order.id)).where(cond))) or 0)
        stmt = (
            select(Order)
            .options(selectinload(Order.items), selectinload(Order.user))
            .where(cond)
            .order_by(Order.created_at.desc())
            .offset(offset)
            .limit(limit)
        )
        orders = (await self.session.execute(stmt)).scalars().all()
        return orders, total

    async def save_admin_order_message(
        self, order_id: int, admin_telegram_id: int, message_id: int
    ) -> None:
        self.session.add(
            OrderAdminMessage(
                order_id=order_id,
                admin_telegram_id=admin_telegram_id,
                message_id=message_id,
            )
        )
        await self.session.commit()

    async def take_order(self, order_id: int, admin_telegram_id: int) -> tuple[bool, Optional[Order]]:
        """Atomically assign order to the first admin who clicks 'Взять в работу'."""
        res = await self.session.execute(
            update(Order)
            .where(Order.id == order_id, Order.status == OrderStatus.NEW, Order.admin_id.is_(None))
            .values(status=OrderStatus.ACCEPTED, admin_id=admin_telegram_id)
        )
        await self.session.commit()
        order = await self.get_order(order_id)
        return (res.rowcount > 0), order

    async def get_order_by_payment_id(self, payment_id: str) -> Optional[Order]:
        stmt = (
            select(Order)
            .options(
                selectinload(Order.items),
                selectinload(Order.user),
                selectinload(Order.admin_messages),
            )
            .where(Order.yookassa_payment_id == payment_id)
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def _recalculate_order_profit(self, order: Order) -> None:
        """Compute YooKassa fee (for online), tax %, and net profit in kopecks."""
        tax_rate = await self.get_tax_rate()
        order.tax_amount = int(round(order.total_amount * (tax_rate / 100.0)))

        if order.payment_method == PaymentMethod.ONLINE:
            fees = await self.get_yookassa_fees()
            ptype = order.yookassa_payment_type or "default"
            fee_pct = fees.get(ptype, fees.get("default", 3.5))
            order.yookassa_fee = int(round(order.total_amount * (fee_pct / 100.0)))
        else:
            order.yookassa_fee = 0

        order.net_profit = (
            order.total_amount
            - order.yookassa_fee
            - order.tax_amount
            - order.buyout_cost
            - order.delivery_expense
        )

    async def set_order_payment_id(self, order_id: int, payment_id: str) -> Optional[Order]:
        order = await self.get_order(order_id)
        if order is None:
            return None
        order.yookassa_payment_id = payment_id
        await self.session.commit()
        return order

    async def mark_order_paid_from_yookassa(
        self, order_id: int, payment_id: str, payment_type: str
    ) -> Optional[Order]:
        order = await self.get_order(order_id)
        if order is None:
            return None
        order.yookassa_payment_id = payment_id
        order.yookassa_payment_type = payment_type or "default"
        order.payment_method = PaymentMethod.ONLINE
        order.payment_status = PaymentStatus.PAID
        await self._recalculate_order_profit(order)
        await self.session.commit()
        return await self.get_order(order_id)

    async def update_order_financials(
        self,
        order_id: int,
        *,
        buyout_cost: Optional[int] = None,
        delivery_expense: Optional[int] = None,
    ) -> Optional[Order]:
        order = await self.get_order(order_id)
        if order is None:
            return None
        if buyout_cost is not None:
            order.buyout_cost = max(0, buyout_cost)
        if delivery_expense is not None:
            order.delivery_expense = max(0, delivery_expense)
        await self._recalculate_order_profit(order)
        await self.session.commit()
        return await self.get_order(order_id)

    async def update_order_status(
        self,
        order_id: int,
        new_status: str,
        *,
        cancel_reason: Optional[str] = None,
        mark_paid: bool = False,
        buyout_cost: Optional[int] = None,
        delivery_expense: Optional[int] = None,
    ) -> Optional[Order]:
        order = await self.get_order(order_id)
        if order is None:
            return None
        order.status = new_status
        if cancel_reason is not None:
            order.cancel_reason = cancel_reason
        if mark_paid:
            order.payment_status = PaymentStatus.PAID
        if buyout_cost is not None:
            order.buyout_cost = max(0, buyout_cost)
        if delivery_expense is not None:
            order.delivery_expense = max(0, delivery_expense)
        await self._recalculate_order_profit(order)
        await self.session.commit()
        return await self.get_order(order_id)

    async def toggle_order_item_out_of_stock(self, order_id: int, item_id: int) -> Optional[Order]:
        order = await self.get_order(order_id)
        if order is None:
            return None
        for item in order.items:
            if item.id == item_id:
                item.out_of_stock = not item.out_of_stock
                break
        order.items_total = sum(
            i.price * i.quantity for i in order.items if not i.out_of_stock
        )
        order.total_amount = order.items_total + order.delivery_cost
        await self.session.commit()
        return await self.get_order(order_id)

    async def change_order_delivery_to_metro(
        self, order_id: int, new_metro: str
    ) -> Optional[Order]:
        order = await self.get_order(order_id)
        if order is None:
            return None
        order.delivery_type = DeliveryType.METRO
        order.address_or_metro = new_metro.strip()
        order.delivery_cost = 0
        order.total_amount = order.items_total
        await self.session.commit()
        return await self.get_order(order_id)

    # ---------------- Stats ----------------

    async def get_stats(self) -> dict[str, tuple[int, int, int]]:
        now = datetime.now(timezone.utc)
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        week_start = today_start - timedelta(days=7)
        month_start = today_start - timedelta(days=30)

        async def _period(since: datetime) -> tuple[int, int, int]:
            stmt = select(
                func.count(Order.id),
                func.coalesce(func.sum(Order.total_amount), 0),
                func.coalesce(func.sum(Order.net_profit), 0),
            ).where(
                Order.created_at >= since,
                Order.status != OrderStatus.CANCELLED,
            )
            row = (await self.session.execute(stmt)).one()
            return int(row[0] or 0), int(row[1] or 0), int(row[2] or 0)

        return {
            "today": await _period(today_start),
            "week": await _period(week_start),
            "month": await _period(month_start),
        }
