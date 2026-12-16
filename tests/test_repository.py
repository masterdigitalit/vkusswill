from __future__ import annotations

import pytest

from bot.db.models import DeliveryType, OrderStatus, PaymentMethod
from bot.db.repository import Repository
from bot.db.session import create_engine_and_sessionmaker, init_db
from bot.utils.formatting import fmt_price, parse_price_to_kopecks


@pytest.mark.asyncio
async def test_full_order_lifecycle() -> None:
    engine, session_factory = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    await init_db(engine)

    async with session_factory() as session:
        repo = Repository(session)
        await repo.ensure_default_settings()
        assert await repo.get_delivery_cost() == 9900
        assert await repo.is_orders_enabled() is True

        # Create category and product
        cat = await repo.create_category("Молочка")
        prod = await repo.create_product(
            category_id=cat.id,
            name="Молоко 3.2%",
            weight="1 л",
            vv_price=12000,
            our_price=6000,
            description="Свежее молоко",
        )
        found = await repo.search_products("молок")
        assert len(found) == 1 and found[0].id == prod.id

        # User adds to cart and creates order
        user = await repo.get_or_create_user(1001, username="buyer", name="Иван")
        qty = await repo.set_cart_item_qty(user.id, prod.id, 2)
        assert qty == 2

        order = await repo.create_order_from_cart(
            user=user,
            customer_name="Иван",
            customer_phone="+79990001122",
            delivery_type=DeliveryType.HOME,
            address_or_metro="ул. Тверская, 1",
            preferred_time="Сегодня 19:00",
            comment="Позвонить за 10 мин",
            payment_method=PaymentMethod.CASH,
        )
        assert order is not None
        assert order.items_total == 12000
        assert order.delivery_cost == 9900
        assert order.total_amount == 21900
        assert await repo.get_cart_items(user.id) == []

        # First admin takes order, second admin cannot
        taken1, order = await repo.take_order(order.id, 5001)
        taken2, _ = await repo.take_order(order.id, 5002)
        assert taken1 is True
        assert taken2 is False
        assert order is not None and order.status == OrderStatus.ACCEPTED

        # Mark item out of stock -> recalculates total
        order = await repo.toggle_order_item_out_of_stock(order.id, order.items[0].id)
        assert order is not None and order.items_total == 0 and order.total_amount == 9900

        # Change delivery home -> metro
        order = await repo.change_order_delivery_to_metro(order.id, "м. Тверская")
        assert order is not None and order.delivery_cost == 0 and order.total_amount == 0

        stats = await repo.get_stats()
        assert stats["today"][0] == 1

    await engine.dispose()


def test_price_helpers() -> None:
    assert fmt_price(9900) == "99 ₽"
    assert fmt_price(12550) == "125.50 ₽"
    assert parse_price_to_kopecks("240") == 24000
    assert parse_price_to_kopecks("199,5") == 19950
    assert parse_price_to_kopecks("abc") is None
