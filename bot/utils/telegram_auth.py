from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Any, Optional
from urllib.parse import parse_qsl


def validate_telegram_init_data(
    init_data: str,
    bot_token: str,
    *,
    max_age_seconds: int = 86400,
    now_ts: Optional[int] = None,
) -> Optional[dict[str, Any]]:
    """
    Validate Telegram WebApp initData signature (HMAC-SHA256).

    Returns parsed payload with 'user' (dict), 'auth_date' (int), 'start_param' (str),
    or None if signature is invalid or expired.
    """
    if not init_data or not bot_token:
        return None

    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=False)
    except ValueError:
        return None

    data: dict[str, str] = dict(pairs)
    received_hash = data.pop("hash", "")
    if not received_hash:
        return None

    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    expected_hash = hmac.new(
        secret_key, data_check_string.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    if not hmac.compare_digest(expected_hash, received_hash):
        return None

    try:
        auth_date = int(data.get("auth_date", "0"))
    except ValueError:
        return None

    current = int(time.time()) if now_ts is None else now_ts
    if auth_date <= 0 or (current - auth_date) > max_age_seconds or (auth_date - current) > 300:
        return None

    user_raw = data.get("user")
    user_obj: Optional[dict[str, Any]] = None
    if user_raw:
        try:
            parsed = json.loads(user_raw)
            if isinstance(parsed, dict) and isinstance(parsed.get("id"), int):
                user_obj = parsed
        except json.JSONDecodeError:
            return None

    if user_obj is None:
        return None

    return {
        "user": user_obj,
        "auth_date": auth_date,
        "start_param": data.get("start_param", ""),
    }


def is_safe_image_url(url: Optional[str]) -> bool:
    """Allow only relative /uploads/ paths or http(s) URLs."""
    if not url:
        return True
    cleaned = url.strip()
    if not cleaned:
        return True
    lower = cleaned.lower()
    return (
        lower.startswith("/uploads/")
        or lower.startswith("https://")
        or lower.startswith("http://")
    )


def validate_image_magic_bytes(content: bytes, ext: str) -> bool:
    """Verify that uploaded image bytes match the declared extension."""
    if len(content) < 12:
        return False
    ext = ext.lower()
    if ext in (".jpg", ".jpeg"):
        return content.startswith(b"\xff\xd8\xff")
    if ext == ".png":
        return content.startswith(b"\x89PNG\r\n\x1a\n")
    if ext == ".gif":
        return content.startswith(b"GIF87a") or content.startswith(b"GIF89a")
    if ext == ".webp":
        return content[:4] == b"RIFF" and content[8:12] == b"WEBP"
    return False
