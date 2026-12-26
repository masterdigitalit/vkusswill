from __future__ import annotations

import json
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, List, Optional, Sequence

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
    ReferralTransaction,
    ReferralTxType,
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
SETTING_REFERRAL_ENABLED = "referral_enabled"  # "1" or "0"
SETTING_REFERRAL_PERCENT = "referral_percent"  # percentage, e.g. "5.0" (0..50)
SETTING_REFERRAL_MAX_PAY_PERCENT = "referral_max_pay_percent"  # max % of goods paid by bonus (0..100)

REFERRAL_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_PRODUCT_EDITABLE_FIELDS = frozenset(
    {"category_id", "name", "description", "photo_file_id", "image_url", "weight", "vv_price", "our_price", "is_active"}
)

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
    SETTING_REFERRAL_ENABLED: "1",
    SETTING_REFERRAL_PERCENT: "5.0",
    SETTING_REFERRAL_MAX_PAY_PERCENT: "50.0",
}


class Repository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.last_referral_reward: Optional[dict[str, Any]] = None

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

    async def is_referral_enabled(self) -> bool:
        return (await self.get_setting(SETTING_REFERRAL_ENABLED)) == "1"

    async def get_referral_percent(self) -> float:
        raw = await self.get_setting(SETTING_REFERRAL_PERCENT)
        try:
            val = float(raw.replace(",", "."))
            return min(50.0, max(0.0, round(val, 2)))
        except ValueError:
            return 5.0

    async def set_referral_percent(self, percent: float) -> float:
        clamped = min(50.0, max(0.0, round(float(percent), 2)))
        await self.set_setting(SETTING_REFERRAL_PERCENT, f"{clamped:g}")
        return clamped

    async def get_referral_max_pay_percent(self) -> float:
        raw = await self.get_setting(SETTING_REFERRAL_MAX_PAY_PERCENT)
        try:
            val = float(raw.replace(",", "."))
            return min(100.0, max(0.0, round(val, 2)))
        except ValueError:
            return 50.0

    async def set_referral_max_pay_percent(self, percent: float) -> float:
        clamped = min(100.0, max(0.0, round(float(percent), 2)))
        await self.set_setting(SETTING_REFERRAL_MAX_PAY_PERCENT, f"{clamped:g}")
        return clamped

    # ---------------- Users & Referrals ----------------

    async def _generate_unique_referral_code(self) -> str:
        for _ in range(20):
            code = "".join(secrets.choice(REFERRAL_CODE_ALPHABET) for _ in range(8))
            exists = await self.session.scalar(
                select(User.id).where(User.referral_code == code)
            )
            if exists is None:
                return code
        return uuid.uuid4().hex[:10].upper()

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
            code = await self._generate_unique_referral_code()
            user = User(
                telegram_id=telegram_id,
                username=username,
                name=name,
                referral_code=code,
            )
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
            if not user.referral_code:
                user.referral_code = await self._generate_unique_referral_code()
                changed = True
            if changed:
                await self.session.commit()
        return user

    async def get_user_by_id(self, user_id: int) -> Optional[User]:
        return await self.session.get(User, user_id)

    async def get_user_by_referral_code(self, raw_code: str) -> Optional[User]:
        code = raw_code.strip().upper()
        if code.startswith("REF_"):
            code = code[4:]
        if not code:
            return None
        result = await self.session.execute(select(User).where(User.referral_code == code))
        return result.scalar_one_or_none()

    async def find_user_by_tg_or_username(self, query: str) -> Optional[User]:
        cleaned = query.strip()
        if not cleaned:
            return None
        if cleaned.startswith("@"):
            cleaned = cleaned[1:]
        if cleaned.isdigit():
            res = await self.session.execute(
                select(User).where(User.telegram_id == int(cleaned))
            )
            return res.scalar_one_or_none()
        res = await self.session.execute(
            select(User).where(func.lower(User.username) == cleaned.lower())
        )
        return res.scalar_one_or_none()

    async def get_effective_referral_percent(self, user: User) -> float:
        if user.custom_referral_percent is not None:
            return min(50.0, max(0.0, round(float(user.custom_referral_percent), 2)))
        return await self.get_referral_percent()

    async def set_user_custom_referral_percent(
        self, user_id: int, percent: Optional[float]
    ) -> Optional[User]:
        user = await self.session.get(User, user_id)
        if user is None:
            return None
        if percent is None:
            user.custom_referral_percent = None
        else:
            user.custom_referral_percent = min(50.0, max(0.0, round(float(percent), 2)))
        await self.session.commit()
        await self.session.refresh(user)
        return user

    async def bind_referrer(
        self, user_id: int, raw_code: str
    ) -> tuple[bool, str, Optional[User]]:
        user = await self.session.get(User, user_id)
        if user is None:
            return False, "Пользователь не найден.", None

        referrer = await self.get_user_by_referral_code(raw_code)
        if referrer is None:
            return False, "Реферальный код не найден.", None

        if referrer.id == user.id:
            return False, "Нельзя использовать собственный реферальный код.", None

        if user.referred_by_id is not None:
            return False, "Реферальный код уже был применён ранее.", None

        if referrer.referred_by_id == user.id:
            return False, "Взаимная реферальная привязка недопустима.", None

        existing_orders = int(
            (await self.session.scalar(select(func.count(Order.id)).where(Order.user_id == user.id)))
            or 0
        )
        if existing_orders > 0:
            return False, "Реферальный код можно применить только до первого заказа.", None

        user.referred_by_id = referrer.id
        user.referred_at = datetime.now(timezone.utc)
        await self.session.commit()
        await self.session.refresh(user)
        return True, "Реферальный код успешно применён!", referrer

    async def calculate_max_bonus_for_order(self, user: User, items_total: int) -> int:
        if items_total <= 0 or user.referral_balance <= 0:
            return 0
        if not await self.is_referral_enabled():
            return 0
        max_pct = await self.get_referral_max_pay_percent()
        cap = int(items_total * (max_pct / 100.0))
        return max(0, min(user.referral_balance, cap))

    async def get_user_referral_summary(self, user_id: int) -> dict[str, Any]:
        user = await self.session.get(User, user_id)
        if user is None:
            return {}
        if not user.referral_code:
            user.referral_code = await self._generate_unique_referral_code()
            await self.session.commit()

        global_percent = await self.get_referral_percent()
        effective_percent = await self.get_effective_referral_percent(user)
        max_pay_percent = await self.get_referral_max_pay_percent()
        referral_enabled = await self.is_referral_enabled()

        invited_count = int(
            (
                await self.session.scalar(
                    select(func.count(User.id)).where(User.referred_by_id == user.id)
                )
            )
            or 0
        )
        active_invited_count = int(
            (
                await self.session.scalar(
                    select(func.count(func.distinct(Order.user_id)))
                    .join(User, Order.user_id == User.id)
                    .where(
                        User.referred_by_id == user.id,
                        Order.status == OrderStatus.COMPLETED,
                    )
                )
            )
            or 0
        )
        user_orders_count = int(
            (await self.session.scalar(select(func.count(Order.id)).where(Order.user_id == user.id)))
            or 0
        )

        tx_rows = (
            await self.session.execute(
                select(ReferralTransaction)
                .where(ReferralTransaction.user_id == user.id)
                .order_by(ReferralTransaction.created_at.desc(), ReferralTransaction.id.desc())
                .limit(20)
            )
        ).scalars().all()

        return {
            "user_id": user.id,
            "referral_code": user.referral_code,
            "referral_enabled": referral_enabled,
            "global_percent": global_percent,
            "custom_percent": user.custom_referral_percent,
            "effective_percent": effective_percent,
            "max_pay_percent": max_pay_percent,
            "balance": user.referral_balance,
            "total_earned": user.referral_total_earned,
            "invited_count": invited_count,
            "active_invited_count": active_invited_count,
            "has_referrer": user.referred_by_id is not None,
            "can_bind_referrer": user.referred_by_id is None and user_orders_count == 0,
            "transactions": [
                {
                    "id": tx.id,
                    "tx_type": tx.tx_type,
                    "amount": tx.amount,
                    "percent_applied": tx.percent_applied,
                    "note": tx.note or "",
                    "order_id": tx.order_id,
                    "created_at": tx.created_at.isoformat() if tx.created_at else "",
                }
                for tx in tx_rows
            ],
        }

    async def get_admin_referral_overview(self, limit: int = 30) -> dict[str, Any]:
        global_percent = await self.get_referral_percent()
        max_pay_percent = await self.get_referral_max_pay_percent()
        referral_enabled = await self.is_referral_enabled()

        total_referred = int(
            (
                await self.session.scalar(
                    select(func.count(User.id)).where(User.referred_by_id.is_not(None))
                )
            )
            or 0
        )
        total_earned = int(
            (
                await self.session.scalar(
                    select(func.coalesce(func.sum(ReferralTransaction.amount), 0)).where(
                        ReferralTransaction.tx_type == ReferralTxType.EARN
                    )
                )
            )
            or 0
        )
        total_spent_raw = int(
            (
                await self.session.scalar(
                    select(func.coalesce(func.sum(ReferralTransaction.amount), 0)).where(
                        ReferralTransaction.tx_type == ReferralTxType.SPEND
                    )
                )
            )
            or 0
        )
        total_refunded = int(
            (
                await self.session.scalar(
                    select(func.coalesce(func.sum(ReferralTransaction.amount), 0)).where(
                        ReferralTransaction.tx_type == ReferralTxType.REFUND
                    )
                )
            )
            or 0
        )
        total_spent_net = max(0, abs(total_spent_raw) - total_refunded)
        total_active_balance = int(
            (await self.session.scalar(select(func.coalesce(func.sum(User.referral_balance), 0))))
            or 0
        )

        invited_counts_rows = (
            await self.session.execute(
                select(User.referred_by_id, func.count(User.id))
                .where(User.referred_by_id.is_not(None))
                .group_by(User.referred_by_id)
            )
        ).all()
        invited_map: dict[int, int] = {int(r[0]): int(r[1]) for r in invited_counts_rows if r[0]}

        users = (
            await self.session.execute(
                select(User)
                .order_by(User.referral_total_earned.desc(), User.referral_balance.desc(), User.id.desc())
                .limit(limit)
            )
        ).scalars().all()

        referrers_out = []
        for u in users:
            eff_pct = (
                min(50.0, max(0.0, round(float(u.custom_referral_percent), 2)))
                if u.custom_referral_percent is not None
                else global_percent
            )
            referrers_out.append(
                {
                    "id": u.id,
                    "telegram_id": u.telegram_id,
                    "username": u.username or "",
                    "name": u.name or "",
                    "referral_code": u.referral_code or "",
                    "invited_count": invited_map.get(u.id, 0),
                    "balance": u.referral_balance,
                    "total_earned": u.referral_total_earned,
                    "custom_percent": u.custom_referral_percent,
                    "effective_percent": eff_pct,
                }
            )
        referrers_out.sort(
            key=lambda x: (x["invited_count"], x["total_earned"], x["balance"], x["custom_percent"] is not None),
            reverse=True,
        )

        return {
            "referral_enabled": referral_enabled,
            "referral_percent": global_percent,
            "referral_max_pay_percent": max_pay_percent,
            "stats": {
                "total_referred_users": total_referred,
                "total_earned": total_earned,
                "total_spent": total_spent_net,
                "total_active_balance": total_active_balance,
            },
            "referrers": referrers_out,
        }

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
            if k not in _PRODUCT_EDITABLE_FIELDS:
                continue
            if k in ("vv_price", "our_price") and (not isinstance(v, int) or v <= 0):
                continue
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

    async def _create_order_from_line_items(
        self,
        *,
        user: User,
        line_items: Sequence[tuple[Product, int]],
        customer_name: str,
        customer_phone: str,
        delivery_type: str,
        address_or_metro: str,
        preferred_time: str,
        comment: Optional[str],
        payment_method: str,
        payment_status: str = PaymentStatus.PENDING,
        yookassa_payment_id: Optional[str] = None,
        use_bonus: bool = False,
        bonus_amount: Optional[int] = None,
        clear_user_cart: bool = False,
    ) -> Optional[Order]:
        if not line_items:
            return None

        items_total = sum(prod.our_price * qty for prod, qty in line_items)
        delivery_cost = (
            await self.get_delivery_cost() if delivery_type == DeliveryType.HOME else 0
        )

        bonus_used = 0
        if use_bonus:
            fresh_user = await self.session.get(User, user.id)
            if fresh_user is not None:
                max_bonus = await self.calculate_max_bonus_for_order(fresh_user, items_total)
                desired = (
                    max_bonus
                    if bonus_amount is None
                    else min(max(0, int(bonus_amount)), max_bonus)
                )
                if desired > 0:
                    debit_res = await self.session.execute(
                        update(User)
                        .where(User.id == fresh_user.id, User.referral_balance >= desired)
                        .values(referral_balance=User.referral_balance - desired)
                    )
                    if debit_res.rowcount and debit_res.rowcount > 0:
                        bonus_used = desired

        total_amount = max(0, items_total - bonus_used) + delivery_cost
        final_payment_status = PaymentStatus.PAID if total_amount == 0 else payment_status

        temp_number = f"TMP-{uuid.uuid4().hex[:12]}"
        order = Order(
            number=temp_number,
            user_id=user.id,
            status=OrderStatus.NEW,
            customer_name=customer_name,
            customer_phone=customer_phone,
            delivery_type=delivery_type,
            address_or_metro=address_or_metro,
            preferred_time=preferred_time,
            comment=comment,
            payment_method=payment_method,
            payment_status=final_payment_status,
            items_total=items_total,
            delivery_cost=delivery_cost,
            bonus_used=bonus_used,
            total_amount=total_amount,
            yookassa_payment_id=yookassa_payment_id,
        )
        self.session.add(order)
        await self.session.flush()
        order.number = f"VV-{order.id + 1000}"

        for prod, qty in line_items:
            self.session.add(
                OrderItem(
                    order_id=order.id,
                    product_id=prod.id,
                    product_name=prod.name,
                    price=prod.our_price,
                    quantity=qty,
                    out_of_stock=False,
                )
            )

        if bonus_used > 0:
            self.session.add(
                ReferralTransaction(
                    user_id=user.id,
                    order_id=order.id,
                    tx_type=ReferralTxType.SPEND,
                    amount=-bonus_used,
                    note=f"Списание в заказе №{order.number}",
                )
            )

        await self._recalculate_order_profit(order)

        if clear_user_cart:
            await self.session.execute(delete(CartItem).where(CartItem.user_id == user.id))
        await self.session.commit()
        return await self.get_order(order.id)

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
        use_bonus: bool = False,
        bonus_amount: Optional[int] = None,
    ) -> Optional[Order]:
        cart_items = await self.get_cart_items(user.id)
        if not cart_items:
            return None
        line_items = [(ci.product, ci.quantity) for ci in cart_items]
        return await self._create_order_from_line_items(
            user=user,
            line_items=line_items,
            customer_name=customer_name,
            customer_phone=customer_phone,
            delivery_type=delivery_type,
            address_or_metro=address_or_metro,
            preferred_time=preferred_time,
            comment=comment,
            payment_method=payment_method,
            payment_status=payment_status,
            yookassa_payment_id=yookassa_payment_id,
            use_bonus=use_bonus,
            bonus_amount=bonus_amount,
            clear_user_cart=True,
        )

    async def create_order_from_items(
        self,
        *,
        user: User,
        items: Sequence[tuple[int, int]],
        customer_name: str,
        customer_phone: str,
        delivery_type: str,
        address_or_metro: str,
        preferred_time: str,
        comment: Optional[str],
        payment_method: str,
        payment_status: str = PaymentStatus.PENDING,
        yookassa_payment_id: Optional[str] = None,
        use_bonus: bool = False,
        bonus_amount: Optional[int] = None,
    ) -> Optional[Order]:
        """Create order directly from (product_id, qty) pairs without modifying persistent bot cart."""
        merged_qty: dict[int, int] = {}
        for prod_id, qty in items:
            if qty > 0:
                merged_qty[prod_id] = min(99, merged_qty.get(prod_id, 0) + qty)
        if not merged_qty:
            return None

        prods = (
            await self.session.execute(
                select(Product).where(
                    Product.id.in_(list(merged_qty.keys())),
                    Product.is_active.is_(True),
                )
            )
        ).scalars().all()
        prod_map = {p.id: p for p in prods}
        line_items = [
            (prod_map[pid], qty) for pid, qty in merged_qty.items() if pid in prod_map
        ]
        if not line_items:
            return None

        return await self._create_order_from_line_items(
            user=user,
            line_items=line_items,
            customer_name=customer_name,
            customer_phone=customer_phone,
            delivery_type=delivery_type,
            address_or_metro=address_or_metro,
            preferred_time=preferred_time,
            comment=comment,
            payment_method=payment_method,
            payment_status=payment_status,
            yookassa_payment_id=yookassa_payment_id,
            use_bonus=use_bonus,
            bonus_amount=bonus_amount,
            clear_user_cart=False,
        )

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
            - order.referral_reward
        )

    async def _accrue_referral_reward(self, order: Order) -> Optional[dict[str, Any]]:
        """Idempotently accrue referral reward to order.user.referred_by on completion."""
        if not await self.is_referral_enabled():
            return None
        if not order.user or not order.user.referred_by_id:
            return None

        existing_tx = await self.session.scalar(
            select(ReferralTransaction.id).where(
                ReferralTransaction.order_id == order.id,
                ReferralTransaction.tx_type == ReferralTxType.EARN,
            )
        )
        if existing_tx is not None:
            return None

        referrer = await self.session.get(User, order.user.referred_by_id)
        if referrer is None or referrer.id == order.user_id:
            return None

        percent = await self.get_effective_referral_percent(referrer)
        if percent <= 0:
            return None

        # Commission is computed only on real paid goods value (excluding delivery & spent bonuses)
        reward_base = max(0, order.items_total - order.bonus_used)
        reward = int(round(reward_base * (percent / 100.0)))
        if reward <= 0:
            return None

        await self.session.execute(
            update(User)
            .where(User.id == referrer.id)
            .values(
                referral_balance=User.referral_balance + reward,
                referral_total_earned=User.referral_total_earned + reward,
            )
        )
        self.session.add(
            ReferralTransaction(
                user_id=referrer.id,
                source_user_id=order.user_id,
                order_id=order.id,
                tx_type=ReferralTxType.EARN,
                amount=reward,
                percent_applied=percent,
                note=f"Заказ №{order.number} ({percent:g}%)",
            )
        )
        order.referral_reward = reward
        order.referral_percent_applied = percent
        await self.session.flush()
        await self.session.refresh(referrer)
        return {
            "referrer_id": referrer.id,
            "referrer_telegram_id": referrer.telegram_id,
            "order_number": order.number,
            "reward": reward,
            "percent": percent,
            "new_balance": referrer.referral_balance,
        }

    async def _refund_order_bonus(self, order: Order) -> bool:
        """Idempotently refund spent referral bonuses when an order is cancelled."""
        if order.bonus_used <= 0:
            return False
        existing_refund = await self.session.scalar(
            select(ReferralTransaction.id).where(
                ReferralTransaction.order_id == order.id,
                ReferralTransaction.tx_type == ReferralTxType.REFUND,
            )
        )
        if existing_refund is not None:
            return False

        await self.session.execute(
            update(User)
            .where(User.id == order.user_id)
            .values(referral_balance=User.referral_balance + order.bonus_used)
        )
        self.session.add(
            ReferralTransaction(
                user_id=order.user_id,
                order_id=order.id,
                tx_type=ReferralTxType.REFUND,
                amount=order.bonus_used,
                note=f"Возврат за отмену заказа №{order.number}",
            )
        )
        return True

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
        self.last_referral_reward = None
        valid_statuses = {s.value for s in OrderStatus}
        if new_status not in valid_statuses:
            raise ValueError(f"Недопустимый статус заказа: {new_status}")

        order = await self.get_order(order_id)
        if order is None:
            return None

        if order.status == OrderStatus.CANCELLED and new_status != OrderStatus.CANCELLED:
            raise ValueError("Отменённый заказ нельзя вернуть в работу")
        if order.status == OrderStatus.COMPLETED and new_status == OrderStatus.CANCELLED:
            raise ValueError("Выполненный заказ нельзя отменить")

        order.status = new_status
        if cancel_reason is not None:
            order.cancel_reason = cancel_reason
        if mark_paid:
            order.payment_status = PaymentStatus.PAID
        if buyout_cost is not None:
            order.buyout_cost = max(0, buyout_cost)
        if delivery_expense is not None:
            order.delivery_expense = max(0, delivery_expense)

        if new_status == OrderStatus.CANCELLED:
            await self._refund_order_bonus(order)
        elif new_status == OrderStatus.COMPLETED:
            self.last_referral_reward = await self._accrue_referral_reward(order)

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
        order.total_amount = max(0, order.items_total - order.bonus_used) + order.delivery_cost
        await self._recalculate_order_profit(order)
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
        order.total_amount = max(0, order.items_total - order.bonus_used)
        await self._recalculate_order_profit(order)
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
