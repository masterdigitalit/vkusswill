from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import List, Optional

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class OrderStatus(StrEnum):
    NEW = "new"
    ACCEPTED = "accepted"
    PURCHASED = "purchased"
    IN_DELIVERY = "in_delivery"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


ORDER_STATUS_LABELS: dict[str, str] = {
    OrderStatus.NEW: "🆕 Новый",
    OrderStatus.ACCEPTED: "👨‍🍳 Принят в работу",
    OrderStatus.PURCHASED: "🛍 Выкуплен",
    OrderStatus.IN_DELIVERY: "🚚 В пути",
    OrderStatus.COMPLETED: "✅ Выполнен",
    OrderStatus.CANCELLED: "❌ Отменён",
}


class DeliveryType(StrEnum):
    METRO = "metro"
    HOME = "home"


DELIVERY_TYPE_LABELS: dict[str, str] = {
    DeliveryType.METRO: "🚇 Встреча у метро / магазина",
    DeliveryType.HOME: "🏠 Доставка до дома",
}


class PaymentMethod(StrEnum):
    CASH = "cash"
    ONLINE = "online"


PAYMENT_METHOD_LABELS: dict[str, str] = {
    PaymentMethod.CASH: "💵 Наличными при получении",
    PaymentMethod.ONLINE: "💳 Онлайн (ЮKassa)",
}


class PaymentStatus(StrEnum):
    PENDING = "pending"
    PAID = "paid"
    REFUNDED = "refunded"


PAYMENT_STATUS_LABELS: dict[str, str] = {
    PaymentStatus.PENDING: "⏳ Не оплачен",
    PaymentStatus.PAID: "✅ Оплачен",
    PaymentStatus.REFUNDED: "↩️ Возврат",
}


class ReferralTxType(StrEnum):
    EARN = "earn"
    SPEND = "spend"
    REFUND = "refund"
    ADMIN_ADJUST = "admin_adjust"


REFERRAL_TX_LABELS: dict[str, str] = {
    ReferralTxType.EARN: "🎁 Начисление за заказ друга",
    ReferralTxType.SPEND: "🛒 Списание на заказ",
    ReferralTxType.REFUND: "↩️ Возврат бонусов при отмене",
    ReferralTxType.ADMIN_ADJUST: "⚙️ Корректировка администратором",
}


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True, nullable=False)
    username: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    phone: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # Реферальная система (балансы в копейках)
    referral_code: Mapped[Optional[str]] = mapped_column(
        String(32), unique=True, index=True, nullable=True
    )
    referred_by_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    referred_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    referral_balance: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    referral_total_earned: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    custom_referral_percent: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    cart_items: Mapped[List["CartItem"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    orders: Mapped[List["Order"]] = relationship(back_populates="user")
    referred_by: Mapped[Optional["User"]] = relationship(
        remote_side=[id], foreign_keys=[referred_by_id]
    )


class Category(Base):
    __tablename__ = "categories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    image_url: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)

    products: Mapped[List["Product"]] = relationship(back_populates="category")


class Product(Base):
    __tablename__ = "products"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    category_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("categories.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    photo_file_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    image_url: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    weight: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    # Цены хранятся в копейках (целое число)
    vv_price: Mapped[int] = mapped_column(Integer, nullable=False)
    our_price: Mapped[int] = mapped_column(Integer, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    category: Mapped["Category"] = relationship(back_populates="products")


class CartItem(Base):
    __tablename__ = "cart_items"
    __table_args__ = (UniqueConstraint("user_id", "product_id", name="uq_cart_user_product"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    product_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("products.id", ondelete="CASCADE"), nullable=False
    )
    quantity: Mapped[int] = mapped_column(Integer, default=1, nullable=False)

    user: Mapped["User"] = relationship(back_populates="cart_items")
    product: Mapped["Product"] = relationship()


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    number: Mapped[str] = mapped_column(String(32), unique=True, index=True, nullable=False)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    status: Mapped[str] = mapped_column(
        String(32), default=OrderStatus.NEW, nullable=False, index=True
    )
    customer_name: Mapped[str] = mapped_column(String(255), nullable=False)
    customer_phone: Mapped[str] = mapped_column(String(64), nullable=False)
    delivery_type: Mapped[str] = mapped_column(String(32), nullable=False)
    address_or_metro: Mapped[str] = mapped_column(String(512), nullable=False)
    preferred_time: Mapped[str] = mapped_column(String(128), nullable=False)
    comment: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    payment_method: Mapped[str] = mapped_column(String(32), nullable=False)
    payment_status: Mapped[str] = mapped_column(
        String(32), default=PaymentStatus.PENDING, nullable=False
    )
    # Суммы в копейках
    items_total: Mapped[int] = mapped_column(Integer, nullable=False)
    delivery_cost: Mapped[int] = mapped_column(Integer, nullable=False)
    bonus_used: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_amount: Mapped[int] = mapped_column(Integer, nullable=False)

    admin_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    yookassa_payment_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    yookassa_payment_type: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # Финансы и расчёт прибыли (в копейках)
    yookassa_fee: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    tax_amount: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    buyout_cost: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    delivery_expense: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    referral_reward: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    referral_percent_applied: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    net_profit: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cancel_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    user: Mapped["User"] = relationship(back_populates="orders")
    items: Mapped[List["OrderItem"]] = relationship(
        back_populates="order", cascade="all, delete-orphan"
    )
    admin_messages: Mapped[List["OrderAdminMessage"]] = relationship(
        back_populates="order", cascade="all, delete-orphan"
    )


class OrderItem(Base):
    __tablename__ = "order_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("orders.id", ondelete="CASCADE"), nullable=False, index=True
    )
    product_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("products.id", ondelete="SET NULL"), nullable=True
    )
    # Название и цена копируются на момент заказа
    product_name: Mapped[str] = mapped_column(String(255), nullable=False)
    price: Mapped[int] = mapped_column(Integer, nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    out_of_stock: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    order: Mapped["Order"] = relationship(back_populates="items")


class OrderAdminMessage(Base):
    """Хранит message_id уведомлений админам, чтобы обновлять карточку у второго админа."""

    __tablename__ = "order_admin_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("orders.id", ondelete="CASCADE"), nullable=False, index=True
    )
    admin_telegram_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    message_id: Mapped[int] = mapped_column(BigInteger, nullable=False)

    order: Mapped["Order"] = relationship(back_populates="admin_messages")


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)


class ReferralTransaction(Base):
    """Журнал начислений, списаний и возвратов реферальных бонусов (в копейках)."""

    __tablename__ = "referral_transactions"
    __table_args__ = (
        UniqueConstraint("order_id", "tx_type", name="uq_ref_tx_order_type"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    source_user_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    order_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("orders.id", ondelete="SET NULL"), nullable=True, index=True
    )
    tx_type: Mapped[str] = mapped_column(String(32), nullable=False)
    amount: Mapped[int] = mapped_column(Integer, nullable=False)
    percent_applied: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    note: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class FSMStateRecord(Base):
    """Хранилище состояний FSM в БД (чтобы состояния не терялись при перезапуске)."""

    __tablename__ = "fsm_states"

    key: Mapped[str] = mapped_column(String(255), primary_key=True)
    state: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    data: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
