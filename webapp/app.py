from __future__ import annotations

import logging
import os
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv

load_dotenv()

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from fastapi import FastAPI, File, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from bot.config import Settings
from bot.db.models import (
    DELIVERY_TYPE_LABELS,
    ORDER_STATUS_LABELS,
    PAYMENT_METHOD_LABELS,
    PAYMENT_STATUS_LABELS,
    REFERRAL_TX_LABELS,
    DeliveryType,
    Order,
    OrderStatus,
    PaymentMethod,
    PaymentStatus,
)
from bot.db.repository import (
    SETTING_DELIVERY_COST,
    SETTING_HELP_TEXT,
    SETTING_ORDERS_ENABLED,
    SETTING_REFERRAL_ENABLED,
    SETTING_TAX_RATE,
    SETTING_WELCOME_TEXT,
    Repository,
)
from bot.db.session import create_engine_and_sessionmaker, init_db
from bot.services.notifications import (
    notify_admins_new_order,
    notify_customer_status_change,
    notify_referrer_new_referral,
    notify_referrer_reward,
)
from bot.services.yookassa import create_yookassa_payment, fetch_yookassa_payment
from bot.utils.formatting import escape, fmt_price
from bot.utils.telegram_auth import (
    is_safe_image_url,
    validate_image_magic_bytes,
    validate_telegram_init_data,
)
from webapp.seed import seed_sample_catalog

logger = logging.getLogger(__name__)

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite+aiosqlite:///./data/bot.db")
STATIC_DIR = Path(__file__).parent / "static"
UPLOADS_DIR = Path("data/uploads")
UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
MAX_UPLOAD_BYTES = 8 * 1024 * 1024

engine, session_factory = create_engine_and_sessionmaker(DATABASE_URL)

_bot: Optional[Bot] = None
_settings: Optional[Settings] = None
_bot_username: str = ""


def _init_optional_bot() -> None:
    global _bot, _settings, _bot_username
    token = os.getenv("BOT_TOKEN", "").strip()
    if token and not token.startswith("1234567890:AAF_your"):
        try:
            _settings = Settings()  # type: ignore[call-arg]
            _bot_username = _settings.bot_username.strip().lstrip("@")
            _bot = Bot(
                token=_settings.bot_token,
                default=DefaultBotProperties(parse_mode=ParseMode.HTML),
            )
            logger.info("Telegram notification bridge enabled")
        except Exception as exc:
            logger.warning("Could not initialize Telegram bot bridge: %s", exc)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global _bot_username
    await init_db(engine)
    async with session_factory() as session:
        repo = Repository(session)
        await repo.ensure_default_settings()
        await seed_sample_catalog(repo)
    _init_optional_bot()
    if _bot is not None and not _bot_username:
        try:
            me = await _bot.get_me()
            _bot_username = me.username or ""
        except Exception as exc:
            logger.warning("Could not fetch bot username: %s", exc)
    yield
    if _bot is not None:
        await _bot.session.close()
    await engine.dispose()


_enable_docs = os.getenv("ENABLE_DOCS", "false").strip().lower() in ("1", "true", "yes")
app = FastAPI(
    title="Mini-Shop Telegram Mini App",
    lifespan=lifespan,
    docs_url="/docs" if _enable_docs else None,
    redoc_url="/redoc" if _enable_docs else None,
    openapi_url="/openapi.json" if _enable_docs else None,
)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):  # type: ignore[no-untyped-def]
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    return response


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
app.mount("/uploads", StaticFiles(directory=str(UPLOADS_DIR)), name="uploads")


def _parse_dev_admin_ids() -> list[int]:
    raw = os.getenv("ADMIN_IDS", "")
    return [int(x.strip()) for x in raw.split(",") if x.strip().isdigit()]


def _resolve_caller(
    x_telegram_init_data: Optional[str],
    x_telegram_id: Optional[str],
    *,
    required: bool = True,
) -> Optional[dict[str, Any]]:
    """
    Resolve Telegram caller identity.

    In production (when BOT_TOKEN is configured), cryptographically verifies
    Telegram.WebApp.initData via HMAC-SHA256. Falls back to X-Telegram-Id only in
    dev mode (no BOT_TOKEN configured or ALLOW_INSECURE_DEV_AUTH=true).
    """
    if _settings is not None:
        if x_telegram_init_data:
            parsed = validate_telegram_init_data(x_telegram_init_data, _settings.bot_token)
            if parsed is None:
                raise HTTPException(status_code=401, detail="Недействительная подпись Telegram WebApp")
            u = parsed["user"]
            full_name = " ".join(
                p for p in (u.get("first_name"), u.get("last_name")) if p
            ).strip()
            return {
                "telegram_id": int(u["id"]),
                "username": u.get("username"),
                "name": full_name or None,
                "start_param": parsed.get("start_param", ""),
                "verified": True,
            }
        if not _settings.allow_insecure_dev_auth:
            if required:
                raise HTTPException(
                    status_code=401,
                    detail="Требуется авторизация через Telegram Mini App",
                )
            return None

    # Local dev / test fallback (no BOT_TOKEN or explicit ALLOW_INSECURE_DEV_AUTH=true)
    if x_telegram_id and x_telegram_id.isdigit():
        return {
            "telegram_id": int(x_telegram_id),
            "username": None,
            "name": None,
            "start_param": "",
            "verified": False,
        }
    return {
        "telegram_id": 999999,
        "username": "webapp_demo",
        "name": None,
        "start_param": "",
        "verified": False,
    }


def _is_admin_caller(caller: Optional[dict[str, Any]]) -> bool:
    if caller is None:
        return False
    tg_id = int(caller["telegram_id"])
    if _settings is not None:
        return bool(_settings.admin_ids) and (tg_id in _settings.admin_ids)
    dev_admins = _parse_dev_admin_ids()
    return (not dev_admins) or (tg_id in dev_admins)


def _check_admin(
    x_telegram_init_data: Optional[str],
    x_telegram_id: Optional[str],
) -> int:
    caller = _resolve_caller(x_telegram_init_data, x_telegram_id, required=True)
    assert caller is not None
    if not _is_admin_caller(caller):
        raise HTTPException(status_code=403, detail="Доступ только для администраторов")
    return int(caller["telegram_id"])


def _demo_payment_allowed() -> bool:
    if _settings is None:
        return True
    return bool(_settings.allow_demo_payment)


def _build_referral_link(code: str, request: Request) -> str:
    bot_user = _bot_username or os.getenv("BOT_USERNAME", "").strip().lstrip("@")
    if bot_user:
        return f"https://t.me/{bot_user}?start=ref_{code}"
    base = (
        (_settings.webapp_url.rstrip("/") if (_settings and _settings.webapp_url) else "")
        or str(request.base_url).rstrip("/")
    )
    return f"{base}/?ref={code}"


def _serialize_order(o: Order, *, include_financials: bool = False) -> dict[str, object]:
    data: dict[str, object] = {
        "id": o.id,
        "number": o.number,
        "status": o.status,
        "status_label": ORDER_STATUS_LABELS.get(o.status, o.status),
        "customer_name": o.customer_name,
        "customer_phone": o.customer_phone,
        "username": o.user.username if o.user else None,
        "delivery_type": o.delivery_type,
        "delivery_label": DELIVERY_TYPE_LABELS.get(o.delivery_type, o.delivery_type),
        "address_or_metro": o.address_or_metro,
        "preferred_time": o.preferred_time,
        "comment": o.comment or "",
        "payment_method": o.payment_method,
        "payment_method_label": PAYMENT_METHOD_LABELS.get(o.payment_method, o.payment_method),
        "payment_status": o.payment_status,
        "payment_status_label": PAYMENT_STATUS_LABELS.get(o.payment_status, o.payment_status),
        "items_total": o.items_total,
        "delivery_cost": o.delivery_cost,
        "bonus_used": o.bonus_used,
        "total_amount": o.total_amount,
        "cancel_reason": o.cancel_reason or "",
        "created_at": o.created_at.isoformat() if o.created_at else "",
        "items": [
            {
                "id": i.id,
                "product_id": i.product_id,
                "product_name": i.product_name,
                "price": i.price,
                "quantity": i.quantity,
                "out_of_stock": i.out_of_stock,
            }
            for i in o.items
        ],
    }
    if include_financials:
        data.update(
            {
                "yookassa_payment_type": o.yookassa_payment_type or "",
                "yookassa_fee": o.yookassa_fee,
                "tax_amount": o.tax_amount,
                "buyout_cost": o.buyout_cost,
                "delivery_expense": o.delivery_expense,
                "referral_reward": o.referral_reward,
                "referral_percent_applied": o.referral_percent_applied,
                "net_profit": o.net_profit,
                "admin_id": o.admin_id,
            }
        )
    return data


# ---------------- Customer API ----------------


class OrderItemPayload(BaseModel):
    product_id: int
    quantity: int = Field(ge=1, le=99)


class CreateOrderPayload(BaseModel):
    telegram_id: int = 999999
    username: Optional[str] = "webapp_demo"
    customer_name: str = Field(min_length=2, max_length=120)
    customer_phone: str = Field(min_length=6, max_length=40)
    delivery_type: str = DeliveryType.METRO
    address_or_metro: str = Field(min_length=2, max_length=300)
    preferred_time: str = Field(min_length=2, max_length=120)
    comment: Optional[str] = Field(default=None, max_length=500)
    payment_method: str = PaymentMethod.CASH
    use_bonus: bool = False
    referral_code: Optional[str] = Field(default=None, max_length=40)
    items: List[OrderItemPayload] = Field(min_length=1, max_length=100)


class ApplyReferralPayload(BaseModel):
    code: str = Field(min_length=2, max_length=40)


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/pay/{order_id}")
async def pay_page(order_id: int) -> FileResponse:
    if not _demo_payment_allowed():
        raise HTTPException(status_code=404, detail="Демо-страница оплаты отключена")
    return FileResponse(STATIC_DIR / "pay.html")


@app.get("/api/orders")
async def list_my_orders(
    x_telegram_init_data: Optional[str] = Header(default=None),
    x_telegram_id: Optional[str] = Header(default=None),
) -> dict[str, object]:
    caller = _resolve_caller(x_telegram_init_data, x_telegram_id, required=True)
    assert caller is not None
    async with session_factory() as session:
        repo = Repository(session)
        user = await repo.get_or_create_user(
            caller["telegram_id"], username=caller.get("username"), name=caller.get("name")
        )
        orders = await repo.list_user_orders(user.id, limit=30)
        return {"orders": [_serialize_order(o, include_financials=False) for o in orders]}


@app.get("/api/orders/{order_id}")
async def get_order_public(
    order_id: int,
    x_telegram_init_data: Optional[str] = Header(default=None),
    x_telegram_id: Optional[str] = Header(default=None),
) -> dict[str, object]:
    caller = _resolve_caller(x_telegram_init_data, x_telegram_id, required=False)
    async with session_factory() as session:
        repo = Repository(session)
        order = await repo.get_order(order_id)
        if not order:
            raise HTTPException(status_code=404, detail="Заказ не найден")

        if _is_admin_caller(caller):
            return _serialize_order(order, include_financials=True)
        if caller is not None and order.user and order.user.telegram_id == caller["telegram_id"]:
            return _serialize_order(order, include_financials=False)

        # Public minimal non-PII summary (no phone, address, name, or internal profit)
        return {
            "id": order.id,
            "number": order.number,
            "status": order.status,
            "payment_method": order.payment_method,
            "payment_status": order.payment_status,
            "total_amount": order.total_amount,
        }


@app.post("/api/orders/{order_id}/cancel")
async def cancel_my_order(
    order_id: int,
    x_telegram_init_data: Optional[str] = Header(default=None),
    x_telegram_id: Optional[str] = Header(default=None),
) -> dict[str, object]:
    caller = _resolve_caller(x_telegram_init_data, x_telegram_id, required=True)
    assert caller is not None
    async with session_factory() as session:
        repo = Repository(session)
        user = await repo.get_or_create_user(
            caller["telegram_id"], username=caller.get("username"), name=caller.get("name")
        )
        order = await repo.get_order(order_id)
        if not order or order.user_id != user.id:
            raise HTTPException(status_code=404, detail="Заказ не найден")
        if order.status != OrderStatus.NEW:
            raise HTTPException(
                status_code=400, detail="Отменить можно только заказ в статусе «Новый»"
            )
        updated = await repo.update_order_status(
            order.id, OrderStatus.CANCELLED, cancel_reason="Отменён покупателем"
        )
        if updated and _bot is not None and _settings is not None:
            for admin_id in _settings.admin_ids:
                try:
                    await _bot.send_message(
                        admin_id,
                        f"❌ Покупатель отменил заказ <b>№{escape(updated.number)}</b>.",
                    )
                except Exception:
                    pass
        return _serialize_order(updated or order, include_financials=False)


@app.get("/api/catalog")
async def get_catalog(
    x_telegram_init_data: Optional[str] = Header(default=None),
    x_telegram_id: Optional[str] = Header(default=None),
) -> dict[str, object]:
    caller = _resolve_caller(x_telegram_init_data, x_telegram_id, required=False)
    is_admin = _is_admin_caller(caller)

    yookassa_shop = os.getenv("YOOKASSA_SHOP_ID", "").strip()
    yookassa_secret = os.getenv("YOOKASSA_SECRET_KEY", "").strip()
    online_enabled = bool(yookassa_shop and yookassa_secret) or _demo_payment_allowed()

    async with session_factory() as session:
        repo = Repository(session)
        categories = await repo.list_categories(only_active=True)
        delivery_cost = await repo.get_delivery_cost()
        orders_enabled = await repo.is_orders_enabled()
        referral_enabled = await repo.is_referral_enabled()
        referral_percent = await repo.get_referral_percent()
        referral_max_pay_percent = await repo.get_referral_max_pay_percent()

        referral_balance = 0
        if caller is not None:
            user = await repo.get_or_create_user(
                caller["telegram_id"], username=caller.get("username"), name=caller.get("name")
            )
            referral_balance = user.referral_balance

        cat_list = []
        prod_list = []
        for c in categories:
            cat_list.append(
                {
                    "id": c.id,
                    "name": c.name,
                    "sort_order": c.sort_order,
                    "image_url": c.image_url or "",
                }
            )
            prods, _ = await repo.list_products_by_category(
                c.id, only_active=True, offset=0, limit=200
            )
            for p in prods:
                prod_list.append(
                    {
                        "id": p.id,
                        "category_id": p.category_id,
                        "name": p.name,
                        "weight": p.weight,
                        "description": p.description or "",
                        "image_url": p.image_url or "",
                        "vv_price": p.vv_price,
                        "our_price": p.our_price,
                    }
                )

        return {
            "is_admin": is_admin,
            "online_payment_enabled": online_enabled,
            "delivery_cost": delivery_cost,
            "orders_enabled": orders_enabled,
            "referral_enabled": referral_enabled,
            "referral_percent": referral_percent,
            "referral_max_pay_percent": referral_max_pay_percent,
            "referral_balance": referral_balance,
            "categories": cat_list,
            "products": prod_list,
        }


@app.get("/api/referral")
async def get_my_referral(
    request: Request,
    x_telegram_init_data: Optional[str] = Header(default=None),
    x_telegram_id: Optional[str] = Header(default=None),
) -> dict[str, object]:
    caller = _resolve_caller(x_telegram_init_data, x_telegram_id, required=True)
    assert caller is not None
    async with session_factory() as session:
        repo = Repository(session)
        user = await repo.get_or_create_user(
            caller["telegram_id"], username=caller.get("username"), name=caller.get("name")
        )
        summary = await repo.get_user_referral_summary(user.id)
        summary["referral_link"] = _build_referral_link(summary["referral_code"], request)
        for tx in summary.get("transactions", []):
            tx["label"] = REFERRAL_TX_LABELS.get(tx["tx_type"], tx["tx_type"])
        return summary


@app.post("/api/referral/apply")
async def apply_referral_code(
    payload: ApplyReferralPayload,
    request: Request,
    x_telegram_init_data: Optional[str] = Header(default=None),
    x_telegram_id: Optional[str] = Header(default=None),
) -> dict[str, object]:
    caller = _resolve_caller(x_telegram_init_data, x_telegram_id, required=True)
    assert caller is not None
    async with session_factory() as session:
        repo = Repository(session)
        user = await repo.get_or_create_user(
            caller["telegram_id"], username=caller.get("username"), name=caller.get("name")
        )
        ok, msg, referrer = await repo.bind_referrer(user.id, payload.code)
        if not ok:
            raise HTTPException(status_code=400, detail=msg)

        if referrer is not None and _bot is not None:
            eff_pct = await repo.get_effective_referral_percent(referrer)
            who = user.name or (f"@{user.username}" if user.username else f"ID {user.telegram_id}")
            await notify_referrer_new_referral(_bot, referrer.telegram_id, who, eff_pct)

        summary = await repo.get_user_referral_summary(user.id)
        summary["referral_link"] = _build_referral_link(summary["referral_code"], request)
        return {"ok": True, "message": msg, "referral": summary}


@app.post("/api/orders")
async def create_order(
    payload: CreateOrderPayload,
    request: Request,
    x_telegram_init_data: Optional[str] = Header(default=None),
    x_telegram_id: Optional[str] = Header(default=None),
) -> dict[str, object]:
    if payload.delivery_type not in (DeliveryType.METRO, DeliveryType.HOME):
        raise HTTPException(status_code=400, detail="Invalid delivery_type")
    if payload.payment_method not in (PaymentMethod.CASH, PaymentMethod.ONLINE):
        raise HTTPException(status_code=400, detail="Invalid payment_method")

    caller = _resolve_caller(x_telegram_init_data, x_telegram_id, required=True)
    assert caller is not None
    # Verified Telegram initData takes strict precedence over client-supplied body fields
    tg_id = caller["telegram_id"] if caller["verified"] else (caller["telegram_id"] if x_telegram_id else payload.telegram_id)
    username = caller["username"] if caller["verified"] else (caller["username"] or payload.username)

    async with session_factory() as session:
        repo = Repository(session)
        if not await repo.is_orders_enabled():
            raise HTTPException(status_code=400, detail="Приём заказов временно приостановлен")

        user = await repo.get_or_create_user(
            telegram_id=tg_id,
            username=username,
            name=payload.customer_name,
        )
        if payload.referral_code:
            ok, _msg, referrer = await repo.bind_referrer(user.id, payload.referral_code)
            if ok and referrer is not None and _bot is not None:
                eff_pct = await repo.get_effective_referral_percent(referrer)
                await notify_referrer_new_referral(
                    _bot, referrer.telegram_id, payload.customer_name, eff_pct
                )

        order = await repo.create_order_from_items(
            user=user,
            items=[(item.product_id, item.quantity) for item in payload.items],
            customer_name=payload.customer_name,
            customer_phone=payload.customer_phone,
            delivery_type=payload.delivery_type,
            address_or_metro=payload.address_or_metro,
            preferred_time=payload.preferred_time,
            comment=payload.comment,
            payment_method=payload.payment_method,
            payment_status=PaymentStatus.PENDING,
            use_bonus=payload.use_bonus,
        )
        if not order:
            raise HTTPException(status_code=400, detail="Корзина пуста или товары недоступны")

        confirmation_url = ""
        if payload.payment_method == PaymentMethod.ONLINE and order.total_amount > 0:
            shop_id = os.getenv("YOOKASSA_SHOP_ID", "").strip()
            secret_key = os.getenv("YOOKASSA_SECRET_KEY", "").strip()
            if shop_id and secret_key:
                return_url = str(request.base_url).rstrip("/") + f"/?paid_order={order.number}"
                yk = await create_yookassa_payment(
                    shop_id=shop_id,
                    secret_key=secret_key,
                    amount_kopecks=order.total_amount,
                    order_id=order.id,
                    order_number=order.number,
                    return_url=return_url,
                    description=f"Заказ №{order.number}",
                )
                if yk and yk.get("payment_id"):
                    await repo.set_order_payment_id(order.id, yk["payment_id"])
                    confirmation_url = yk.get("confirmation_url", "")
            elif _demo_payment_allowed():
                confirmation_url = f"/pay/{order.id}"

        # Notify admins (with direct Mini App link) & customer in Telegram bot
        if _bot is not None and _settings is not None:
            await notify_admins_new_order(_bot, repo, _settings, order)
            try:
                await _bot.send_message(
                    tg_id,
                    f"✅ <b>Заказ №{escape(order.number)} принят!</b>\n"
                    f"Итого: <b>{fmt_price(order.total_amount)}</b>. Скоро с вами свяжемся.",
                )
            except Exception:
                pass

        res = _serialize_order(order, include_financials=False)
        res["confirmation_url"] = confirmation_url
        return res


# ---------------- YooKassa Webhook ----------------


@app.post("/api/yookassa/webhook")
async def yookassa_webhook(request: Request) -> dict[str, object]:
    """Handle YooKassa payment.succeeded / refund.succeeded webhook callbacks."""
    body: Dict[str, Any] = await request.json()
    event_type = str(body.get("event", ""))
    obj = body.get("object", {}) or {}

    payment_id = str(obj.get("id", "")).strip()
    metadata = obj.get("metadata", {}) or {}
    payment_method_obj = obj.get("payment_method", {}) or {}
    payment_type = str(payment_method_obj.get("type", "default"))

    shop_id = os.getenv("YOOKASSA_SHOP_ID", "").strip()
    secret_key = os.getenv("YOOKASSA_SECRET_KEY", "").strip()
    yookassa_configured = bool(shop_id and secret_key)

    if not yookassa_configured and not _demo_payment_allowed():
        raise HTTPException(status_code=403, detail="Демо-вебхук оплаты отключён")

    verified_payment: Optional[dict[str, object]] = None
    if yookassa_configured:
        if not payment_id:
            raise HTTPException(status_code=400, detail="Отсутствует payment_id")
        verified_payment = await fetch_yookassa_payment(
            shop_id=shop_id, secret_key=secret_key, payment_id=payment_id
        )
        if verified_payment is None:
            raise HTTPException(status_code=403, detail="Платёж не подтверждён в ЮKassa")
        metadata = verified_payment.get("metadata", {}) or {}  # type: ignore[assignment]
        payment_type = str(verified_payment.get("payment_type", "default"))

    async with session_factory() as session:
        repo = Repository(session)
        order: Optional[Order] = None
        if metadata.get("order_id"):
            try:
                order = await repo.get_order(int(metadata["order_id"]))
            except (ValueError, TypeError):
                order = None
        if order is None and payment_id:
            order = await repo.get_order_by_payment_id(payment_id)

        if order is None:
            logger.warning("YooKassa webhook: order not found for payment_id=%s", payment_id)
            return {"ok": True, "matched": False}

        if event_type == "payment.succeeded":
            if verified_payment is not None:
                if verified_payment.get("status") != "succeeded":
                    raise HTTPException(status_code=400, detail="Платёж не в статусе succeeded")
                if int(verified_payment.get("amount_kopecks", 0)) != order.total_amount:  # type: ignore[arg-type]
                    raise HTTPException(status_code=400, detail="Сумма платежа не совпадает с заказом")
            if order.payment_status == PaymentStatus.PAID:
                return {"ok": True, "matched": True, "already_paid": True}

            updated = await repo.mark_order_paid_from_yookassa(order.id, payment_id, payment_type)
            if updated and _bot is not None and _settings is not None:
                if updated.user:
                    try:
                        await _bot.send_message(
                            updated.user.telegram_id,
                            f"💳 <b>Оплата по заказу №{escape(updated.number)} прошла успешно!</b>\n"
                            f"Сумма: <b>{fmt_price(updated.total_amount)}</b>.",
                        )
                    except Exception:
                        pass
                for admin_id in _settings.admin_ids:
                    try:
                        await _bot.send_message(
                            admin_id,
                            f"💳 <b>Оплачен заказ №{escape(updated.number)}</b> ({escape(payment_type)})\n"
                            f"Сумма: {fmt_price(updated.total_amount)} | Комиссия ЮKassa: {fmt_price(updated.yookassa_fee)} | Налог: {fmt_price(updated.tax_amount)}",
                        )
                    except Exception:
                        pass
        elif event_type == "refund.succeeded":
            if verified_payment is not None and verified_payment.get("status") not in ("canceled", "succeeded"):
                raise HTTPException(status_code=400, detail="Некорректный статус возврата")
            order.payment_status = PaymentStatus.REFUNDED
            await session.commit()

    return {"ok": True, "matched": True}


# ---------------- Admin API ----------------


@app.post("/api/admin/upload")
async def admin_upload_image(
    file: UploadFile = File(...),
    x_telegram_init_data: Optional[str] = Header(default=None),
    x_telegram_id: Optional[str] = Header(default=None),
) -> dict[str, str]:
    _check_admin(x_telegram_init_data, x_telegram_id)
    ext = Path(file.filename or "img.jpg").suffix.lower()
    if ext not in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
        raise HTTPException(status_code=400, detail="Поддерживаются только JPG, PNG, WEBP, GIF")

    chunks: list[bytes] = []
    total_size = 0
    while True:
        chunk = await file.read(64 * 1024)
        if not chunk:
            break
        total_size += len(chunk)
        if total_size > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=400, detail="Файл слишком большой (макс. 8 МБ)")
        chunks.append(chunk)
    content = b"".join(chunks)

    if not validate_image_magic_bytes(content, ext):
        raise HTTPException(status_code=400, detail="Содержимое файла не соответствует формату изображения")

    fname = f"{uuid.uuid4().hex}{ext}"
    dest = UPLOADS_DIR / fname
    dest.write_bytes(content)
    return {"url": f"/uploads/{fname}"}


@app.get("/api/admin/orders")
async def admin_list_orders(
    status: str = "all",
    x_telegram_init_data: Optional[str] = Header(default=None),
    x_telegram_id: Optional[str] = Header(default=None),
) -> dict[str, object]:
    _check_admin(x_telegram_init_data, x_telegram_id)
    async with session_factory() as session:
        repo = Repository(session)
        orders, total = await repo.list_orders_by_filter(status, offset=0, limit=50)
        return {"total": total, "orders": [_serialize_order(o, include_financials=True) for o in orders]}


@app.post("/api/admin/orders/{order_id}/take")
async def admin_take_order(
    order_id: int,
    x_telegram_init_data: Optional[str] = Header(default=None),
    x_telegram_id: Optional[str] = Header(default=None),
) -> dict[str, object]:
    admin_id = _check_admin(x_telegram_init_data, x_telegram_id)
    async with session_factory() as session:
        repo = Repository(session)
        taken, order = await repo.take_order(order_id, admin_id)
        if not order:
            raise HTTPException(status_code=404, detail="Заказ не найден")
        if taken and _bot is not None:
            await notify_customer_status_change(_bot, order, OrderStatus.ACCEPTED)
        return {"taken": taken, "order": _serialize_order(order, include_financials=True)}


class StatusUpdatePayload(BaseModel):
    status: OrderStatus
    cancel_reason: Optional[str] = Field(default=None, max_length=500)
    buyout_cost: Optional[int] = Field(default=None, ge=0)
    delivery_expense: Optional[int] = Field(default=None, ge=0)


@app.post("/api/admin/orders/{order_id}/status")
async def admin_update_order_status(
    order_id: int,
    payload: StatusUpdatePayload,
    x_telegram_init_data: Optional[str] = Header(default=None),
    x_telegram_id: Optional[str] = Header(default=None),
) -> dict[str, object]:
    _check_admin(x_telegram_init_data, x_telegram_id)
    async with session_factory() as session:
        repo = Repository(session)
        try:
            order = await repo.update_order_status(
                order_id,
                payload.status.value,
                cancel_reason=payload.cancel_reason,
                mark_paid=(payload.status == OrderStatus.COMPLETED),
                buyout_cost=payload.buyout_cost,
                delivery_expense=payload.delivery_expense,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        if not order:
            raise HTTPException(status_code=404, detail="Заказ не найден")
        if _bot is not None:
            await notify_customer_status_change(_bot, order, payload.status.value)
            if repo.last_referral_reward:
                await notify_referrer_reward(_bot, repo.last_referral_reward)
        return _serialize_order(order, include_financials=True)


@app.post("/api/admin/orders/{order_id}/items/{item_id}/oos")
async def admin_toggle_oos(
    order_id: int,
    item_id: int,
    x_telegram_init_data: Optional[str] = Header(default=None),
    x_telegram_id: Optional[str] = Header(default=None),
) -> dict[str, object]:
    _check_admin(x_telegram_init_data, x_telegram_id)
    async with session_factory() as session:
        repo = Repository(session)
        order = await repo.toggle_order_item_out_of_stock(order_id, item_id)
        if not order:
            raise HTTPException(status_code=404, detail="Заказ не найден")
        return _serialize_order(order, include_financials=True)


class ChangeMetroPayload(BaseModel):
    metro: str = Field(min_length=2, max_length=200)


@app.post("/api/admin/orders/{order_id}/metro")
async def admin_change_metro(
    order_id: int,
    payload: ChangeMetroPayload,
    x_telegram_init_data: Optional[str] = Header(default=None),
    x_telegram_id: Optional[str] = Header(default=None),
) -> dict[str, object]:
    _check_admin(x_telegram_init_data, x_telegram_id)
    async with session_factory() as session:
        repo = Repository(session)
        order = await repo.change_order_delivery_to_metro(order_id, payload.metro)
        if not order:
            raise HTTPException(status_code=404, detail="Заказ не найден")
        if _bot is not None and order.user:
            try:
                await _bot.send_message(
                    order.user.telegram_id,
                    f"ℹ️ По заказу <b>№{escape(order.number)}</b> доставка изменена на встречу у метро: "
                    f"<b>{escape(order.address_or_metro)}</b> (доставка 0 ₽, итого: <b>{fmt_price(order.total_amount)}</b>).",
                )
            except Exception:
                pass
        return _serialize_order(order, include_financials=True)


@app.get("/api/admin/products")
async def admin_list_products(
    x_telegram_init_data: Optional[str] = Header(default=None),
    x_telegram_id: Optional[str] = Header(default=None),
) -> dict[str, object]:
    _check_admin(x_telegram_init_data, x_telegram_id)
    async with session_factory() as session:
        repo = Repository(session)
        categories = await repo.list_categories(only_active=False)
        cats_out = [
            {
                "id": c.id,
                "name": c.name,
                "sort_order": c.sort_order,
                "is_active": c.is_active,
                "image_url": c.image_url or "",
            }
            for c in categories
        ]
        prods_out = []
        for c in categories:
            prods, _ = await repo.list_products_by_category(c.id, only_active=False, offset=0, limit=200)
            for p in prods:
                prods_out.append(
                    {
                        "id": p.id,
                        "category_id": p.category_id,
                        "category_name": c.name,
                        "name": p.name,
                        "weight": p.weight,
                        "description": p.description or "",
                        "image_url": p.image_url or "",
                        "vv_price": p.vv_price,
                        "our_price": p.our_price,
                        "is_active": p.is_active,
                    }
                )
        return {"categories": cats_out, "products": prods_out}


class CreateProductPayload(BaseModel):
    category_id: int
    name: str = Field(min_length=2, max_length=200)
    weight: str = Field(default="", max_length=64)
    vv_price: int = Field(gt=0)
    our_price: Optional[int] = Field(default=None, gt=0)
    description: Optional[str] = Field(default=None, max_length=2000)
    image_url: Optional[str] = Field(default=None, max_length=512)


@app.post("/api/admin/products")
async def admin_create_product(
    payload: CreateProductPayload,
    x_telegram_init_data: Optional[str] = Header(default=None),
    x_telegram_id: Optional[str] = Header(default=None),
) -> dict[str, object]:
    _check_admin(x_telegram_init_data, x_telegram_id)
    if not is_safe_image_url(payload.image_url):
        raise HTTPException(status_code=400, detail="Недопустимый URL изображения")
    async with session_factory() as session:
        repo = Repository(session)
        our_price = payload.our_price if payload.our_price and payload.our_price > 0 else payload.vv_price // 2
        prod = await repo.create_product(
            category_id=payload.category_id,
            name=payload.name,
            weight=payload.weight,
            vv_price=payload.vv_price,
            our_price=our_price,
            description=payload.description,
            image_url=payload.image_url,
        )
        return {"id": prod.id, "name": prod.name}


class UpdateProductPayload(BaseModel):
    name: Optional[str] = Field(default=None, min_length=2, max_length=200)
    weight: Optional[str] = Field(default=None, max_length=64)
    vv_price: Optional[int] = Field(default=None, gt=0)
    our_price: Optional[int] = Field(default=None, gt=0)
    description: Optional[str] = Field(default=None, max_length=2000)
    image_url: Optional[str] = Field(default=None, max_length=512)
    is_active: Optional[bool] = None


@app.patch("/api/admin/products/{product_id}")
async def admin_update_product(
    product_id: int,
    payload: UpdateProductPayload,
    x_telegram_init_data: Optional[str] = Header(default=None),
    x_telegram_id: Optional[str] = Header(default=None),
) -> dict[str, object]:
    _check_admin(x_telegram_init_data, x_telegram_id)
    if payload.image_url is not None and not is_safe_image_url(payload.image_url):
        raise HTTPException(status_code=400, detail="Недопустимый URL изображения")
    fields = {k: v for k, v in payload.model_dump().items() if v is not None}
    async with session_factory() as session:
        repo = Repository(session)
        prod = await repo.update_product(product_id, **fields)
        if not prod:
            raise HTTPException(status_code=404, detail="Товар не найден")
        return {"id": prod.id, "is_active": prod.is_active}


@app.delete("/api/admin/products/{product_id}")
async def admin_delete_product(
    product_id: int,
    x_telegram_init_data: Optional[str] = Header(default=None),
    x_telegram_id: Optional[str] = Header(default=None),
) -> dict[str, object]:
    _check_admin(x_telegram_init_data, x_telegram_id)
    async with session_factory() as session:
        repo = Repository(session)
        ok = await repo.delete_product(product_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Товар не найден")
        return {"deleted": True}


class CreateCategoryPayload(BaseModel):
    name: str = Field(min_length=2, max_length=120)


@app.post("/api/admin/categories")
async def admin_create_category(
    payload: CreateCategoryPayload,
    x_telegram_init_data: Optional[str] = Header(default=None),
    x_telegram_id: Optional[str] = Header(default=None),
) -> dict[str, object]:
    _check_admin(x_telegram_init_data, x_telegram_id)
    async with session_factory() as session:
        repo = Repository(session)
        cat = await repo.create_category(payload.name)
        return {"id": cat.id, "name": cat.name}


class UpdateCategoryPayload(BaseModel):
    name: Optional[str] = Field(default=None, min_length=2, max_length=120)
    is_active: Optional[bool] = None
    image_url: Optional[str] = Field(default=None, max_length=512)


@app.patch("/api/admin/categories/{category_id}")
async def admin_update_category(
    category_id: int,
    payload: UpdateCategoryPayload,
    x_telegram_init_data: Optional[str] = Header(default=None),
    x_telegram_id: Optional[str] = Header(default=None),
) -> dict[str, object]:
    _check_admin(x_telegram_init_data, x_telegram_id)
    if payload.image_url is not None and not is_safe_image_url(payload.image_url):
        raise HTTPException(status_code=400, detail="Недопустимый URL изображения")
    async with session_factory() as session:
        repo = Repository(session)
        cat = await repo.update_category(
            category_id,
            name=payload.name,
            is_active=payload.is_active,
            image_url=payload.image_url,
        )
        if not cat:
            raise HTTPException(status_code=404, detail="Категория не найдена")
        return {"id": cat.id, "is_active": cat.is_active, "image_url": cat.image_url or ""}


@app.get("/api/admin/referrals")
async def admin_get_referrals(
    x_telegram_init_data: Optional[str] = Header(default=None),
    x_telegram_id: Optional[str] = Header(default=None),
) -> dict[str, object]:
    _check_admin(x_telegram_init_data, x_telegram_id)
    async with session_factory() as session:
        repo = Repository(session)
        return await repo.get_admin_referral_overview(limit=50)


class UpdateUserReferralPayload(BaseModel):
    custom_referral_percent: Optional[float] = Field(default=None, ge=0.0, le=50.0)


@app.patch("/api/admin/referrals/{user_id}")
async def admin_update_user_referral(
    user_id: int,
    payload: UpdateUserReferralPayload,
    x_telegram_init_data: Optional[str] = Header(default=None),
    x_telegram_id: Optional[str] = Header(default=None),
) -> dict[str, object]:
    _check_admin(x_telegram_init_data, x_telegram_id)
    async with session_factory() as session:
        repo = Repository(session)
        user = await repo.set_user_custom_referral_percent(user_id, payload.custom_referral_percent)
        if not user:
            raise HTTPException(status_code=404, detail="Пользователь не найден")
        eff = await repo.get_effective_referral_percent(user)
        return {
            "id": user.id,
            "custom_referral_percent": user.custom_referral_percent,
            "effective_percent": eff,
        }


@app.get("/api/admin/settings")
async def admin_get_settings(
    x_telegram_init_data: Optional[str] = Header(default=None),
    x_telegram_id: Optional[str] = Header(default=None),
) -> dict[str, object]:
    _check_admin(x_telegram_init_data, x_telegram_id)
    async with session_factory() as session:
        repo = Repository(session)
        stats = await repo.get_stats()
        return {
            "delivery_cost": await repo.get_delivery_cost(),
            "orders_enabled": await repo.is_orders_enabled(),
            "tax_rate": await repo.get_tax_rate(),
            "yookassa_fees": await repo.get_yookassa_fees(),
            "referral_enabled": await repo.is_referral_enabled(),
            "referral_percent": await repo.get_referral_percent(),
            "referral_max_pay_percent": await repo.get_referral_max_pay_percent(),
            "welcome_text": await repo.get_setting(SETTING_WELCOME_TEXT),
            "help_text": await repo.get_setting(SETTING_HELP_TEXT),
            "stats": {
                "today": {"count": stats["today"][0], "revenue": stats["today"][1], "profit": stats["today"][2]},
                "week": {"count": stats["week"][0], "revenue": stats["week"][1], "profit": stats["week"][2]},
                "month": {"count": stats["month"][0], "revenue": stats["month"][1], "profit": stats["month"][2]},
            },
        }


class UpdateSettingsPayload(BaseModel):
    delivery_cost: Optional[int] = Field(default=None, ge=0)
    orders_enabled: Optional[bool] = None
    tax_rate: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    yookassa_fees: Optional[Dict[str, float]] = None
    referral_enabled: Optional[bool] = None
    referral_percent: Optional[float] = Field(default=None, ge=0.0, le=50.0)
    referral_max_pay_percent: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    welcome_text: Optional[str] = None
    help_text: Optional[str] = None


@app.patch("/api/admin/settings")
async def admin_update_settings(
    payload: UpdateSettingsPayload,
    x_telegram_init_data: Optional[str] = Header(default=None),
    x_telegram_id: Optional[str] = Header(default=None),
) -> dict[str, object]:
    _check_admin(x_telegram_init_data, x_telegram_id)
    async with session_factory() as session:
        repo = Repository(session)
        if payload.delivery_cost is not None:
            await repo.set_setting(SETTING_DELIVERY_COST, str(max(0, payload.delivery_cost)))
        if payload.orders_enabled is not None:
            await repo.set_setting(SETTING_ORDERS_ENABLED, "1" if payload.orders_enabled else "0")
        if payload.tax_rate is not None:
            await repo.set_setting(SETTING_TAX_RATE, str(max(0.0, payload.tax_rate)))
        if payload.yookassa_fees is not None:
            await repo.set_yookassa_fees(payload.yookassa_fees)
        if payload.referral_enabled is not None:
            await repo.set_setting(SETTING_REFERRAL_ENABLED, "1" if payload.referral_enabled else "0")
        if payload.referral_percent is not None:
            await repo.set_referral_percent(payload.referral_percent)
        if payload.referral_max_pay_percent is not None:
            await repo.set_referral_max_pay_percent(payload.referral_max_pay_percent)
        if payload.welcome_text is not None:
            await repo.set_setting(SETTING_WELCOME_TEXT, payload.welcome_text)
        if payload.help_text is not None:
            await repo.set_setting(SETTING_HELP_TEXT, payload.help_text)
        return {"ok": True}
