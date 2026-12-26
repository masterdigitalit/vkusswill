from __future__ import annotations

import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

import pytest

from bot.db.models import DeliveryType, OrderStatus, PaymentMethod, ReferralTxType
from bot.db.repository import Repository
from bot.db.session import create_engine_and_sessionmaker, init_db
from bot.utils.formatting import fmt_percent, fmt_price
from bot.utils.telegram_auth import (
    is_safe_image_url,
    validate_image_magic_bytes,
    validate_telegram_init_data,
)


def _make_signed_init_data(
    bot_token: str,
    user: dict[str, object],
    *,
    auth_date: int | None = None,
    start_param: str = "",
) -> str:
    payload: dict[str, str] = {
        "auth_date": str(int(time.time()) if auth_date is None else auth_date),
        "user": json.dumps(user, separators=(",", ":"), ensure_ascii=False),
    }
    if start_param:
        payload["start_param"] = start_param
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(payload.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    sig = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    payload["hash"] = sig
    return urlencode(payload)


@pytest.mark.asyncio
async def test_referral_configurable_percent_and_lifecycle() -> None:
    engine, session_factory = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    await init_db(engine)

    async with session_factory() as session:
        repo = Repository(session)
        await repo.ensure_default_settings()

        # Default referral settings
        assert await repo.is_referral_enabled() is True
        assert await repo.get_referral_percent() == 5.0
        assert await repo.get_referral_max_pay_percent() == 50.0

        # Change global referral percent to 10%
        assert await repo.set_referral_percent(10.0) == 10.0
        assert await repo.get_referral_percent() == 10.0
        # Clamping bounds check
        assert await repo.set_referral_percent(85.0) == 50.0
        assert await repo.set_referral_percent(7.5) == 7.5

        cat = await repo.create_category("Фрукты")
        prod = await repo.create_product(
            category_id=cat.id,
            name="Манго",
            weight="500 г",
            vv_price=40000,
            our_price=20000,  # 200 RUB
        )

        referrer = await repo.get_or_create_user(101, username="alice", name="Алиса")
        friend = await repo.get_or_create_user(202, username="bob", name="Боб")
        assert referrer.referral_code and friend.referral_code
        assert referrer.referral_code != friend.referral_code

        # Anti-fraud: cannot self-refer
        ok_self, _, _ = await repo.bind_referrer(referrer.id, referrer.referral_code)
        assert ok_self is False

        # Valid referral binding (with REF_ prefix normalization)
        ok_bind, _, bound_ref = await repo.bind_referrer(friend.id, f"ref_{referrer.referral_code.lower()}")
        assert ok_bind is True
        assert bound_ref is not None and bound_ref.id == referrer.id

        # Anti-fraud: cannot re-bind or create circular binding
        ok_rebind, _, _ = await repo.bind_referrer(friend.id, referrer.referral_code)
        assert ok_rebind is False
        ok_cycle, _, _ = await repo.bind_referrer(referrer.id, friend.referral_code)
        assert ok_cycle is False

        # Friend creates order for 1000 RUB (5 x 200 RUB)
        order = await repo.create_order_from_items(
            user=friend,
            items=[(prod.id, 5)],
            customer_name="Боб",
            customer_phone="+79991112233",
            delivery_type=DeliveryType.METRO,
            address_or_metro="м. Тверская",
            preferred_time="Сегодня 18:00",
            comment=None,
            payment_method=PaymentMethod.CASH,
        )
        assert order is not None
        assert order.items_total == 100000
        assert order.total_amount == 100000

        # Complete order -> accrues 7.5% of 1000 RUB = 75 RUB (7500 kopecks)
        completed = await repo.update_order_status(order.id, OrderStatus.COMPLETED, mark_paid=True)
        assert completed is not None
        assert completed.referral_reward == 7500
        assert completed.referral_percent_applied == 7.5
        assert repo.last_referral_reward is not None
        assert repo.last_referral_reward["reward"] == 7500

        # Idempotency: completing again must NOT double-credit
        await repo.update_order_status(order.id, OrderStatus.COMPLETED, mark_paid=True)
        assert repo.last_referral_reward is None

        ref_summary = await repo.get_user_referral_summary(referrer.id)
        assert ref_summary["balance"] == 7500
        assert ref_summary["total_earned"] == 7500
        assert ref_summary["invited_count"] == 1
        assert ref_summary["active_invited_count"] == 1

        # Custom per-user percentage override (15% for VIP partner)
        await repo.set_user_custom_referral_percent(referrer.id, 15.0)
        order2 = await repo.create_order_from_items(
            user=friend,
            items=[(prod.id, 2)],  # 400 RUB
            customer_name="Боб",
            customer_phone="+79991112233",
            delivery_type=DeliveryType.METRO,
            address_or_metro="м. Киевская",
            preferred_time="Завтра",
            comment=None,
            payment_method=PaymentMethod.CASH,
        )
        assert order2 is not None
        completed2 = await repo.update_order_status(order2.id, OrderStatus.COMPLETED, mark_paid=True)
        assert completed2 is not None
        # 15% of 400 RUB = 60 RUB (6000 kopecks)
        assert completed2.referral_reward == 6000
        assert completed2.referral_percent_applied == 15.0

        # Referrer now has 75 + 60 = 135 RUB (13500 kopecks)
        # Spend bonus on 200 RUB order with max_pay_percent=50% -> max 100 RUB (10000 kopecks)
        ref_order = await repo.create_order_from_items(
            user=referrer,
            items=[(prod.id, 1)],  # 200 RUB
            customer_name="Алиса",
            customer_phone="+79990001122",
            delivery_type=DeliveryType.HOME,  # +99 RUB delivery
            address_or_metro="ул. Арбат, 1",
            preferred_time="Вечером",
            comment=None,
            payment_method=PaymentMethod.CASH,
            use_bonus=True,
        )
        assert ref_order is not None
        assert ref_order.bonus_used == 10000
        assert ref_order.total_amount == 19900  # (200 - 100) + 99

        ref_after_spend = await repo.get_user_by_id(referrer.id)
        assert ref_after_spend is not None and ref_after_spend.referral_balance == 3500

        # Cancel order -> bonus is refunded automatically (and idempotently)
        cancelled = await repo.update_order_status(
            ref_order.id, OrderStatus.CANCELLED, cancel_reason="Передумала"
        )
        assert cancelled is not None and cancelled.status == OrderStatus.CANCELLED
        ref_after_cancel = await repo.get_user_by_id(referrer.id)
        assert ref_after_cancel is not None and ref_after_cancel.referral_balance == 13500

        # Cannot transition cancelled order back to completed
        with pytest.raises(ValueError):
            await repo.update_order_status(ref_order.id, OrderStatus.COMPLETED)

        # Cannot bind referrer after user already placed an order
        stranger = await repo.get_or_create_user(303, username="charlie", name="Чарли")
        ok_late, _, _ = await repo.bind_referrer(referrer.id, stranger.referral_code or "")
        assert ok_late is False

        # Admin overview
        overview = await repo.get_admin_referral_overview()
        assert overview["referral_percent"] == 7.5
        assert overview["stats"]["total_referred_users"] == 1
        assert overview["stats"]["total_earned"] == 13500
        assert overview["stats"]["total_active_balance"] == 13500
        assert overview["stats"]["total_spent"] == 0  # spent 10000 was refunded

        # Reset custom percent back to global default
        await repo.set_user_custom_referral_percent(referrer.id, None)
        ref_reset = await repo.get_user_by_id(referrer.id)
        assert ref_reset is not None
        assert await repo.get_effective_referral_percent(ref_reset) == 7.5

    await engine.dispose()


def test_telegram_init_data_and_security_helpers() -> None:
    token = "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"
    user = {"id": 777123, "username": "tester", "first_name": "Max"}

    valid_init = _make_signed_init_data(token, user, start_param="ref_ABCD1234")
    parsed = validate_telegram_init_data(valid_init, token)
    assert parsed is not None
    assert parsed["user"]["id"] == 777123
    assert parsed["start_param"] == "ref_ABCD1234"

    # Tampered data must fail
    tampered = valid_init.replace("777123", "999999")
    assert validate_telegram_init_data(tampered, token) is None

    # Wrong bot token must fail
    assert validate_telegram_init_data(valid_init, "999999:WRONG_TOKEN") is None

    # Expired auth_date (> 24h old) must fail
    expired = _make_signed_init_data(token, user, auth_date=int(time.time()) - 90000)
    assert validate_telegram_init_data(expired, token) is None

    # Safe URL validation
    assert is_safe_image_url("/uploads/abc.jpg") is True
    assert is_safe_image_url("https://example.com/pic.png") is True
    assert is_safe_image_url("javascript:alert(1)") is False
    assert is_safe_image_url("data:image/svg+xml,<svg/>") is False

    # Image magic bytes
    assert validate_image_magic_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 20, ".jpg") is True
    assert validate_image_magic_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 20, ".png") is True
    assert validate_image_magic_bytes(b"<script>alert(1)</script>", ".jpg") is False

    # Formatting helper
    assert fmt_percent(5.0) == "5%"
    assert fmt_percent(7.5) == "7.5%"
    assert fmt_price(-5000) == "−50 ₽"


@pytest.mark.asyncio
async def test_legacy_db_migration_adds_referral_columns() -> None:
    """Verify init_db cleanly migrates a pre-referral SQLite schema and backfills codes."""
    from sqlalchemy import text

    engine, session_factory = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "CREATE TABLE users ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "telegram_id BIGINT NOT NULL UNIQUE, "
                "username VARCHAR(255), "
                "name VARCHAR(255), "
                "phone VARCHAR(64), "
                "created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP NOT NULL)"
            )
        )
        await conn.execute(
            text("INSERT INTO users (telegram_id, username, name) VALUES (555, 'legacy', 'Legacy')")
        )

    await init_db(engine)

    async with session_factory() as session:
        repo = Repository(session)
        user = await repo.get_or_create_user(555)
        assert user.referral_code is not None and len(user.referral_code) >= 8
        assert user.referral_balance == 0
        assert user.custom_referral_percent is None

    await engine.dispose()


async def _asgi_request(
    asgi_app,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    json_body: dict[str, object] | None = None,
) -> tuple[int, dict[str, str], dict[str, object]]:
    body_bytes = json.dumps(json_body).encode("utf-8") if json_body is not None else b""
    raw_headers = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in (headers or {}).items()]
    if json_body is not None:
        raw_headers.append((b"content-type", b"application/json"))

    path_only, _, query_str = path.partition("?")
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method.upper(),
        "scheme": "https",
        "path": path_only,
        "raw_path": path_only.encode("ascii"),
        "query_string": query_str.encode("ascii"),
        "headers": raw_headers,
        "server": ("vkusshop.duckdns.org", 443),
        "client": ("127.0.0.1", 12345),
    }

    sent_body = False

    async def receive() -> dict[str, object]:
        nonlocal sent_body
        if not sent_body:
            sent_body = True
            return {"type": "http.request", "body": body_bytes, "more_body": False}
        return {"type": "http.disconnect"}

    status_code = 0
    resp_headers: dict[str, str] = {}
    resp_chunks: list[bytes] = []

    async def send(message: dict[str, object]) -> None:
        nonlocal status_code
        if message["type"] == "http.response.start":
            status_code = int(message["status"])  # type: ignore[arg-type]
            for k, v in message.get("headers", []):  # type: ignore[union-attr]
                resp_headers[k.decode("latin-1").lower()] = v.decode("latin-1")
        elif message["type"] == "http.response.body":
            resp_chunks.append(bytes(message.get("body", b"")))  # type: ignore[arg-type]

    await asgi_app(scope, receive, send)
    raw_resp = b"".join(resp_chunks).decode("utf-8")
    parsed_json = json.loads(raw_resp) if raw_resp else {}
    return status_code, resp_headers, parsed_json


@pytest.mark.asyncio
async def test_webapp_security_and_referral_api(monkeypatch: pytest.MonkeyPatch) -> None:
    from bot.config import Settings
    import webapp.app as webapp_mod

    test_engine, test_sf = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    await init_db(test_engine)
    async with test_sf() as session:
        repo = Repository(session)
        await repo.ensure_default_settings()
        cat = await repo.create_category("Молочка")
        prod = await repo.create_product(
            category_id=cat.id, name="Сырники", weight="240 г", vv_price=20000, our_price=10000
        )

    bot_token = "987654:TEST_BOT_TOKEN_FOR_HMAC_SIGNING"
    prod_settings = Settings(
        bot_token=bot_token,
        admin_ids=[9001],
        bot_username="test_shop_bot",
        allow_insecure_dev_auth=False,
        allow_demo_payment=False,
    )
    monkeypatch.setattr(webapp_mod, "engine", test_engine)
    monkeypatch.setattr(webapp_mod, "session_factory", test_sf)
    monkeypatch.setattr(webapp_mod, "_settings", prod_settings)
    monkeypatch.setattr(webapp_mod, "_bot", None)
    monkeypatch.setattr(webapp_mod, "_bot_username", "test_shop_bot")
    monkeypatch.delenv("YOOKASSA_SHOP_ID", raising=False)
    monkeypatch.delenv("YOOKASSA_SECRET_KEY", raising=False)

    admin_init = _make_signed_init_data(bot_token, {"id": 9001, "username": "boss", "first_name": "Admin"})
    ref_init = _make_signed_init_data(bot_token, {"id": 1001, "username": "alice", "first_name": "Alice"})
    friend_init = _make_signed_init_data(bot_token, {"id": 1002, "username": "bob", "first_name": "Bob"})

    # 1. Spoofed X-Telegram-Id without signed initData MUST be rejected (401)
    st, hdrs, _ = await _asgi_request(
        webapp_mod.app, "GET", "/api/admin/referrals", headers={"X-Telegram-Id": "9001"}
    )
    assert st == 401
    assert hdrs.get("x-content-type-options") == "nosniff"

    # 2. Signed non-admin user MUST get 403 on admin endpoint
    st, _, _ = await _asgi_request(
        webapp_mod.app, "GET", "/api/admin/referrals", headers={"X-Telegram-Init-Data": ref_init}
    )
    assert st == 403

    # 3. Demo webhook MUST be blocked when YooKassa keys unset and allow_demo_payment=False
    st, _, _ = await _asgi_request(
        webapp_mod.app,
        "POST",
        "/api/yookassa/webhook",
        json_body={"event": "payment.succeeded", "object": {"id": "fake", "metadata": {"order_id": "1"}}},
    )
    assert st == 403

    # 4. Referrer fetches personal referral link & code
    st, _, ref_data = await _asgi_request(
        webapp_mod.app, "GET", "/api/referral", headers={"X-Telegram-Init-Data": ref_init}
    )
    assert st == 200
    ref_code = str(ref_data["referral_code"])
    assert ref_data["referral_link"] == f"https://t.me/test_shop_bot?start=ref_{ref_code}"

    # 5. Friend applies referral code
    st, _, apply_res = await _asgi_request(
        webapp_mod.app,
        "POST",
        "/api/referral/apply",
        headers={"X-Telegram-Init-Data": friend_init},
        json_body={"code": ref_code},
    )
    assert st == 200 and apply_res["ok"] is True

    # 6. Admin sets global referral percent to 12.5%
    st, _, _ = await _asgi_request(
        webapp_mod.app,
        "PATCH",
        "/api/admin/settings",
        headers={"X-Telegram-Init-Data": admin_init},
        json_body={"referral_percent": 12.5, "referral_max_pay_percent": 50.0},
    )
    assert st == 200

    # 7. Friend places order for 400 RUB (4 x 100 RUB)
    st, _, order_res = await _asgi_request(
        webapp_mod.app,
        "POST",
        "/api/orders",
        headers={"X-Telegram-Init-Data": friend_init},
        json_body={
            "telegram_id": 9001,  # Attempted spoofing in body MUST be ignored!
            "customer_name": "Боб",
            "customer_phone": "+79998887766",
            "delivery_type": "metro",
            "address_or_metro": "м. Тверская",
            "preferred_time": "Сегодня",
            "payment_method": "cash",
            "items": [{"product_id": prod.id, "quantity": 4}],
        },
    )
    assert st == 200
    order_id = int(order_res["id"])  # type: ignore[arg-type]
    assert "net_profit" not in order_res  # Customers must not see internal profit

    # 8. Unauthenticated GET /api/orders/{id} MUST NOT leak PII or profit
    st, _, pub_order = await _asgi_request(webapp_mod.app, "GET", f"/api/orders/{order_id}")
    assert st == 200
    assert "customer_phone" not in pub_order
    assert "customer_name" not in pub_order
    assert "address_or_metro" not in pub_order
    assert "net_profit" not in pub_order

    # 9. Admin marks order COMPLETED -> referrer earns 12.5% of 400 RUB = 50 RUB (5000 kopecks)
    st, _, completed_res = await _asgi_request(
        webapp_mod.app,
        "POST",
        f"/api/admin/orders/{order_id}/status",
        headers={"X-Telegram-Init-Data": admin_init},
        json_body={"status": "completed"},
    )
    assert st == 200
    assert completed_res["referral_reward"] == 5000
    assert completed_res["referral_percent_applied"] == 12.5
    assert "net_profit" in completed_res

    # 10. Admin sets custom 20% rate for referrer and verifies overview
    st, _, ref_after = await _asgi_request(
        webapp_mod.app, "GET", "/api/referral", headers={"X-Telegram-Init-Data": ref_init}
    )
    assert st == 200 and ref_after["balance"] == 5000
    ref_user_id = int(ref_after["user_id"])  # type: ignore[arg-type]

    st, _, custom_res = await _asgi_request(
        webapp_mod.app,
        "PATCH",
        f"/api/admin/referrals/{ref_user_id}",
        headers={"X-Telegram-Init-Data": admin_init},
        json_body={"custom_referral_percent": 20.0},
    )
    assert st == 200 and custom_res["effective_percent"] == 20.0

    await test_engine.dispose()

