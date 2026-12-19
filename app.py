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
    SETTING_TAX_RATE,
    SETTING_WELCOME_TEXT,
    Repository,
)
from bot.db.session import create_engine_and_sessionmaker, init_db
from bot.services.notifications import (
    notify_admins_new_order,
    notify_customer_status_change,
)
from bot.services.yookassa import create_yookassa_payment
from bot.utils.formatting import escape, fmt_price
from webapp.seed import seed_sample_catalog

logger = logging.getLogger(__name__)

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite+aiosqlite:///./data/bot.db")
STATIC_DIR = Path(__file__).parent / "static"
UPLOADS_DIR = Path("data/uploads")
UPLOADS_DIR.mkdir(parents=True, exist_ok=True)

engine, session_factory = create_engine_and_sessionmaker(DATABASE_URL)

_bot: Optional[Bot] = None
_settings: Optional[Settings] = None


def _init_optional_bot() -> None:
    global _bot, _settings
    token = os.getenv("BOT_TOKEN", "").strip()
    if token and not token.startswith("1234567890:AAF_your"):
        try:
            _settings = Settings()  # type: ignore[call-arg]
            _bot = Bot(
                token=_settings.bot_token,
                default=DefaultBotProperties(parse_mode=ParseMode.HTML),
            )
            logger.info("Telegram notification bridge enabled")
        except Exception as exc:
            logger.warning("Could not initialize Telegram bot bridge: %s", exc)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await init_db(engine)
    async with session_factory() as session:
        repo = Repository(session)
        await repo.ensure_default_settings()
        await seed_sample_catalog(repo)
    _init_optional_bot()
    yield
    if _bot is not None:
        await _bot.session.close()
    await engine.dispose()


app = FastAPI(title="Mini-Shop Telegram Mini App", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
app.mount("/uploads", StaticFiles(directory=str(UPLOADS_DIR)), name="uploads")


def _check_admin(x_telegram_id: Optional[str]) -> int:
    admin_ids = _settings.admin_ids if _settings else []
    tg_id = int(x_telegram_id) if (x_telegram_id and x_telegram_id.isdigit()) else 999999
    if admin_ids and tg_id not in admin_ids:
        raise HTTPException(status_code=403, detail="Доступ только для администраторов")
    return tg_id


def _serialize_order(o: Order) -> dict[str, object]:
    return {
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
        "yookassa_payment_type": o.yookassa_payment_type or "",
        "items_total": o.items_total,
        "delivery_cost": o.delivery_cost,
        "total_amount": o.total_amount,
        "yookassa_fee": o.yookassa_fee,
        "tax_amount": o.tax_amount,
        "buyout_cost": o.buyout_cost,
        "delivery_expense": o.delivery_expense,
        "net_profit": o.net_profit,
        "admin_id": o.admin_id,
        "cancel_reason": o.cancel_reason or "",
        "created_at": o.created_at.isoformat() if o.created_at else "",
        "items": [
            {
                "id": i.id,
                "product_name": i.product_name,
                "price": i.price,
                "quantity": i.quantity,
                "out_of_stock": i.out_of_stock,
            }
            for i in o.items
        ],
    }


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
    comment: Optional[str] = None
    payment_method: str = PaymentMethod.CASH
    items: List[OrderItemPayload] = Field(min_length=1)


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/pay/{order_id}")
async def pay_page(order_id: int) -> FileResponse:
    return FileResponse(STATIC_DIR / "pay.html")


@app.get("/api/orders")
async def list_my_orders(
    x_telegram_id: Optional[str] = Header(default=None),
) -> dict[str, object]:
    tg_id = int(x_telegram_id) if (x_telegram_id and x_telegram_id.isdigit()) else 999999
    async with session_factory() as session:
        repo = Repository(session)
        user = await repo.get_or_create_user(tg_id)
        orders = await repo.list_user_orders(user.id, limit=30)
        return {"orders": [_serialize_order(o) for o in orders]}


@app.get("/api/orders/{order_id}")
async def get_order_public(order_id: int) -> dict[str, object]:
    async with session_factory() as session:
        repo = Repository(session)
        order = await repo.get_order(order_id)
        if not order:
            raise HTTPException(status_code=404, detail="Заказ не найден")
        return _serialize_order(order)


@app.post("/api/orders/{order_id}/cancel")
async def cancel_my_order(
    order_id: int, x_telegram_id: Optional[str] = Header(default=None)
) -> dict[str, object]:
    tg_id = int(x_telegram_id) if (x_telegram_id and x_telegram_id.isdigit()) else 999999
    async with session_factory() as session:
        repo = Repository(session)
        user = await repo.get_or_create_user(tg_id)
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
        return _serialize_order(updated or order)


@app.get("/api/catalog")
async def get_catalog(x_telegram_id: Optional[str] = Header(default=None)) -> dict[str, object]:
    admin_ids = _settings.admin_ids if _settings else []
    tg_id = int(x_telegram_id) if (x_telegram_id and x_telegram_id.isdigit()) else 999999
    is_admin = (not admin_ids) or (tg_id in admin_ids)

    yookassa_shop = os.getenv("YOOKASSA_SHOP_ID", "").strip()
    yookassa_secret = os.getenv("YOOKASSA_SECRET_KEY", "").strip()
    online_enabled = bool(yookassa_shop and yookassa_secret)

    async with session_factory() as session:
        repo = Repository(session)
        categories = await repo.list_categories(only_active=True)
        delivery_cost = await repo.get_delivery_cost()
        orders_enabled = await repo.is_orders_enabled()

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
            "categories": cat_list,
            "products": prod_list,
        }


@app.post("/api/orders")
async def create_order(payload: CreateOrderPayload, request: Request) -> dict[str, object]:
    if payload.delivery_type not in (DeliveryType.METRO, DeliveryType.HOME):
        raise HTTPException(status_code=400, detail="Invalid delivery_type")

    async with session_factory() as session:
        repo = Repository(session)
        if not await repo.is_orders_enabled():
            raise HTTPException(status_code=400, detail="Приём заказов временно приостановлен")

        user = await repo.get_or_create_user(
            telegram_id=payload.telegram_id,
            username=payload.username,
            name=payload.customer_name,
        )
        await repo.clear_cart(user.id)
        for item in payload.items:
            await repo.set_cart_item_qty(user.id, item.product_id, item.quantity)

        order = await repo.create_order_from_cart(
            user=user,
            customer_name=payload.customer_name,
            customer_phone=payload.customer_phone,
            delivery_type=payload.delivery_type,
            address_or_metro=payload.address_or_metro,
            preferred_time=payload.preferred_time,
            comment=payload.comment,
            payment_method=payload.payment_method,
            payment_status=PaymentStatus.PENDING,
        )
        if not order:
            raise HTTPException(status_code=400, detail="Корзина пуста или товары недоступны")

        confirmation_url = ""
        if payload.payment_method == PaymentMethod.ONLINE:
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
            else:
                # Built-in card/SBP payment page when YooKassa keys are not set yet
                confirmation_url = f"/pay/{order.id}"

        # Notify admins (with direct Mini App link) & customer in Telegram bot
        if _bot is not None and _settings is not None:
            await notify_admins_new_order(_bot, repo, _settings, order)
            try:
                await _bot.send_message(
                    payload.telegram_id,
                    f"✅ <b>Заказ №{escape(order.number)} принят!</b>\n"
                    f"Итого: <b>{fmt_price(order.total_amount)}</b>. Скоро с вами свяжемся.",
                )
            except Exception:
                pass

        res = _serialize_order(order)
        res["confirmation_url"] = confirmation_url
        return res


# ---------------- YooKassa Webhook ----------------


@app.post("/api/yookassa/webhook")
async def yookassa_webhook(request: Request) -> dict[str, object]:
    """Handle YooKassa payment.succeeded / refund.succeeded webhook callbacks."""
    body: Dict[str, Any] = await request.json()
    event_type = body.get("event", "")
    obj = body.get("object", {}) or {}

    payment_id = str(obj.get("id", ""))
    metadata = obj.get("metadata", {}) or {}
    payment_method_obj = obj.get("payment_method", {}) or {}
    payment_type = str(payment_method_obj.get("type", "default"))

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
            order.payment_status = PaymentStatus.REFUNDED
            await session.commit()

    return {"ok": True, "matched": True}


# ---------------- Admin API ----------------


@app.post("/api/admin/upload")
async def admin_upload_image(
    file: UploadFile = File(...),
    x_telegram_id: Optional[str] = Header(default=None),
) -> dict[str, str]:
    _check_admin(x_telegram_id)
    ext = Path(file.filename or "img.jpg").suffix.lower()
    if ext not in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
        raise HTTPException(status_code=400, detail="Поддерживаются только JPG, PNG, WEBP, GIF")
    fname = f"{uuid.uuid4().hex}{ext}"
    dest = UPLOADS_DIR / fname
    content = await file.read()
    if len(content) > 8 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Файл слишком большой (макс. 8 МБ)")
    dest.write_bytes(content)
    return {"url": f"/uploads/{fname}"}


@app.get("/api/admin/orders")
async def admin_list_orders(
    status: str = "all",
    x_telegram_id: Optional[str] = Header(default=None),
) -> dict[str, object]:
    _check_admin(x_telegram_id)
    async with session_factory() as session:
        repo = Repository(session)
        orders, total = await repo.list_orders_by_filter(status, offset=0, limit=50)
        return {"total": total, "orders": [_serialize_order(o) for o in orders]}


@app.post("/api/admin/orders/{order_id}/take")
async def admin_take_order(
    order_id: int, x_telegram_id: Optional[str] = Header(default=None)
) -> dict[str, object]:
    admin_id = _check_admin(x_telegram_id)
    async with session_factory() as session:
        repo = Repository(session)
        taken, order = await repo.take_order(order_id, admin_id)
        if not order:
            raise HTTPException(status_code=404, detail="Заказ не найден")
        if taken and _bot is not None:
            await notify_customer_status_change(_bot, order, OrderStatus.ACCEPTED)
        return {"taken": taken, "order": _serialize_order(order)}


class StatusUpdatePayload(BaseModel):
    status: str
    cancel_reason: Optional[str] = None
    buyout_cost: Optional[int] = None
    delivery_expense: Optional[int] = None


@app.post("/api/admin/orders/{order_id}/status")
async def admin_update_order_status(
    order_id: int,
    payload: StatusUpdatePayload,
    x_telegram_id: Optional[str] = Header(default=None),
) -> dict[str, object]:
    _check_admin(x_telegram_id)
    async with session_factory() as session:
        repo = Repository(session)
        order = await repo.update_order_status(
            order_id,
            payload.status,
            cancel_reason=payload.cancel_reason,
            mark_paid=(payload.status == OrderStatus.COMPLETED),
            buyout_cost=payload.buyout_cost,
            delivery_expense=payload.delivery_expense,
        )
        if not order:
            raise HTTPException(status_code=404, detail="Заказ не найден")
        if _bot is not None:
            await notify_customer_status_change(_bot, order, payload.status)
        return _serialize_order(order)


@app.post("/api/admin/orders/{order_id}/items/{item_id}/oos")
async def admin_toggle_oos(
    order_id: int,
    item_id: int,
    x_telegram_id: Optional[str] = Header(default=None),
) -> dict[str, object]:
    _check_admin(x_telegram_id)
    async with session_factory() as session:
        repo = Repository(session)
        order = await repo.toggle_order_item_out_of_stock(order_id, item_id)
        if not order:
            raise HTTPException(status_code=404, detail="Заказ не найден")
        return _serialize_order(order)


class ChangeMetroPayload(BaseModel):
    metro: str = Field(min_length=2, max_length=200)


@app.post("/api/admin/orders/{order_id}/metro")
async def admin_change_metro(
    order_id: int,
    payload: ChangeMetroPayload,
    x_telegram_id: Optional[str] = Header(default=None),
) -> dict[str, object]:
    _check_admin(x_telegram_id)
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
        return _serialize_order(order)


@app.get("/api/admin/products")
async def admin_list_products(
    x_telegram_id: Optional[str] = Header(default=None),
) -> dict[str, object]:
    _check_admin(x_telegram_id)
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
    weight: str = ""
    vv_price: int = Field(gt=0)
    our_price: Optional[int] = None
    description: Optional[str] = None
    image_url: Optional[str] = None


@app.post("/api/admin/products")
async def admin_create_product(
    payload: CreateProductPayload,
    x_telegram_id: Optional[str] = Header(default=None),
) -> dict[str, object]:
    _check_admin(x_telegram_id)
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
    name: Optional[str] = None
    weight: Optional[str] = None
    vv_price: Optional[int] = None
    our_price: Optional[int] = None
    description: Optional[str] = None
    image_url: Optional[str] = None
    is_active: Optional[bool] = None


@app.patch("/api/admin/products/{product_id}")
async def admin_update_product(
    product_id: int,
    payload: UpdateProductPayload,
    x_telegram_id: Optional[str] = Header(default=None),
) -> dict[str, object]:
    _check_admin(x_telegram_id)
    fields = {k: v for k, v in payload.model_dump().items() if v is not None}
    async with session_factory() as session:
        repo = Repository(session)
        prod = await repo.update_product(product_id, **fields)
        if not prod:
            raise HTTPException(status_code=404, detail="Товар не найден")
        return {"id": prod.id, "is_active": prod.is_active}


@app.delete("/api/admin/products/{product_id}")
async def admin_delete_product(
    product_id: int, x_telegram_id: Optional[str] = Header(default=None)
) -> dict[str, object]:
    _check_admin(x_telegram_id)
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
    x_telegram_id: Optional[str] = Header(default=None),
) -> dict[str, object]:
    _check_admin(x_telegram_id)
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
    x_telegram_id: Optional[str] = Header(default=None),
) -> dict[str, object]:
    _check_admin(x_telegram_id)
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
        return {"id": cat.id, "is_active": cat.is_active}


@app.get("/api/admin/settings")
async def admin_get_settings(
    x_telegram_id: Optional[str] = Header(default=None),
) -> dict[str, object]:
    _check_admin(x_telegram_id)
    async with session_factory() as session:
        repo = Repository(session)
        stats = await repo.get_stats()
        return {
            "delivery_cost": await repo.get_delivery_cost(),
            "orders_enabled": await repo.is_orders_enabled(),
            "tax_rate": await repo.get_tax_rate(),
            "yookassa_fees": await repo.get_yookassa_fees(),
            "welcome_text": await repo.get_setting(SETTING_WELCOME_TEXT),
            "help_text": await repo.get_setting(SETTING_HELP_TEXT),
            "stats": {
                "today": {"count": stats["today"][0], "revenue": stats["today"][1], "profit": stats["today"][2]},
                "week": {"count": stats["week"][0], "revenue": stats["week"][1], "profit": stats["week"][2]},
                "month": {"count": stats["month"][0], "revenue": stats["month"][1], "profit": stats["month"][2]},
            },
        }


class UpdateSettingsPayload(BaseModel):
    delivery_cost: Optional[int] = None
    orders_enabled: Optional[bool] = None
    tax_rate: Optional[float] = None
    yookassa_fees: Optional[Dict[str, float]] = None
    welcome_text: Optional[str] = None
    help_text: Optional[str] = None


@app.patch("/api/admin/settings")
async def admin_update_settings(
    payload: UpdateSettingsPayload,
    x_telegram_id: Optional[str] = Header(default=None),
) -> dict[str, object]:
    _check_admin(x_telegram_id)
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
        if payload.welcome_text is not None:
            await repo.set_setting(SETTING_WELCOME_TEXT, payload.welcome_text)
        if payload.help_text is not None:
            await repo.set_setting(SETTING_HELP_TEXT, payload.help_text)
        return {"ok": True}
