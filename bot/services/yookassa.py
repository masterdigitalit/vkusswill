from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Optional

from yookassa import Configuration, Payment

logger = logging.getLogger(__name__)


def _create_payment_sync(
    *,
    shop_id: str,
    secret_key: str,
    amount_kopecks: int,
    order_id: int,
    order_number: str,
    return_url: str,
    description: str,
) -> dict[str, str]:
    Configuration.account_id = shop_id
    Configuration.secret_key = secret_key

    payment = Payment.create(
        {
            "amount": {
                "value": f"{amount_kopecks / 100:.2f}",
                "currency": "RUB",
            },
            "confirmation": {
                "type": "redirect",
                "return_url": return_url,
            },
            "capture": True,
            "description": description[:128],
            "metadata": {
                "order_id": str(order_id),
                "order_number": order_number,
            },
        },
        str(uuid.uuid4()),
    )
    return {
        "payment_id": str(payment.id),
        "confirmation_url": str(payment.confirmation.confirmation_url),
    }


async def create_yookassa_payment(
    *,
    shop_id: str,
    secret_key: str,
    amount_kopecks: int,
    order_id: int,
    order_number: str,
    return_url: str,
    description: str,
) -> Optional[dict[str, str]]:
    """Create a payment via official yookassa SDK and return {payment_id, confirmation_url}."""
    if not shop_id or not secret_key:
        return None
    try:
        return await asyncio.to_thread(
            _create_payment_sync,
            shop_id=shop_id,
            secret_key=secret_key,
            amount_kopecks=amount_kopecks,
            order_id=order_id,
            order_number=order_number,
            return_url=return_url,
            description=description,
        )
    except Exception as exc:
        logger.exception("YooKassa SDK payment creation failed: %s", exc)
        return None


def _fetch_payment_sync(
    *,
    shop_id: str,
    secret_key: str,
    payment_id: str,
) -> dict[str, object]:
    Configuration.account_id = shop_id
    Configuration.secret_key = secret_key
    payment = Payment.find_one(payment_id)
    amount_val = getattr(payment.amount, "value", "0") if payment.amount else "0"
    amount_kopecks = int(round(float(str(amount_val)) * 100))
    pm = getattr(payment, "payment_method", None)
    payment_type = str(getattr(pm, "type", "default") or "default") if pm else "default"
    metadata = getattr(payment, "metadata", None) or {}
    return {
        "id": str(payment.id),
        "status": str(payment.status),
        "amount_kopecks": amount_kopecks,
        "currency": str(getattr(payment.amount, "currency", "RUB") if payment.amount else "RUB"),
        "payment_type": payment_type,
        "metadata": dict(metadata) if isinstance(metadata, dict) else {},
    }


async def fetch_yookassa_payment(
    *,
    shop_id: str,
    secret_key: str,
    payment_id: str,
) -> Optional[dict[str, object]]:
    """Fetch authoritative payment state directly from YooKassa API."""
    if not shop_id or not secret_key or not payment_id:
        return None
    try:
        return await asyncio.to_thread(
            _fetch_payment_sync,
            shop_id=shop_id,
            secret_key=secret_key,
            payment_id=payment_id,
        )
    except Exception as exc:
        logger.exception("YooKassa SDK payment lookup failed for %s: %s", payment_id, exc)
        return None
