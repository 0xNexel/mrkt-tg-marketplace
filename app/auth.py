from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
from dataclasses import dataclass
from urllib.parse import parse_qsl

from app.config import Settings

TON_ADDRESS_RE = re.compile(r"^(?:EQ|UQ|kQ|0Q)[A-Za-z0-9_-]{46}$|^-?\d:[0-9a-fA-F]{64}$")
RELAYER_MAX_SKEW_SEC = 300


class AuthError(Exception):
    pass


@dataclass(frozen=True)
class AuthenticatedUser:
    tg_id: int
    username: str
    first_name: str
    is_demo: bool = False


def validate_ton_address(addr: str) -> bool:
    return bool(TON_ADDRESS_RE.fullmatch(addr.strip()))


def verify_telegram_init_data(
    init_data: str,
    bot_token: str,
    max_age_sec: int = 86_400,
    now_ts: int | None = None,
) -> AuthenticatedUser:
    if not bot_token:
        raise AuthError("Bot token is not configured for initData verification.")
    if not init_data or not init_data.strip():
        raise AuthError("Missing Telegram initData.")

    pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=False)
    data = dict(pairs)
    received_hash = data.pop("hash", "")
    if not received_hash or len(received_hash) != 64:
        raise AuthError("Missing or malformed initData hash.")

    auth_date_raw = data.get("auth_date", "")
    if not auth_date_raw.isdigit():
        raise AuthError("Missing or invalid auth_date.")
    auth_date = int(auth_date_raw)
    current = int(time.time()) if now_ts is None else now_ts
    if auth_date > current + 60 or current - auth_date > max_age_sec:
        raise AuthError("initData has expired.")

    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(data.items(), key=lambda kv: kv[0]))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    expected_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(expected_hash, received_hash.lower()):
        raise AuthError("Invalid initData HMAC signature.")

    user_raw = data.get("user")
    if not user_raw:
        raise AuthError("Missing user payload in initData.")
    try:
        user_obj = json.loads(user_raw)
    except json.JSONDecodeError as exc:
        raise AuthError("Malformed user JSON in initData.") from exc

    tg_id = user_obj.get("id")
    if not isinstance(tg_id, int) or tg_id <= 0:
        raise AuthError("Invalid user id in initData.")
    username = str(user_obj.get("username") or "").strip()[:64]
    first_name = str(user_obj.get("first_name") or f"User {tg_id}").strip()[:64]
    return AuthenticatedUser(tg_id=tg_id, username=username, first_name=first_name, is_demo=False)


def verify_relayer_hmac(
    raw_body: bytes,
    signature_hex: str,
    timestamp_raw: str,
    secret: str,
    now_ts: int | None = None,
    max_skew_sec: int = RELAYER_MAX_SKEW_SEC,
) -> None:
    if not secret:
        raise AuthError("Relayer HMAC secret is not configured.")
    if not signature_hex or not timestamp_raw or not timestamp_raw.isdigit():
        raise AuthError("Missing relayer signature or timestamp header.")
    ts = int(timestamp_raw)
    current = int(time.time()) if now_ts is None else now_ts
    if abs(current - ts) > max_skew_sec:
        raise AuthError("Relayer request timestamp is outside the replay window.")
    signed_payload = f"{timestamp_raw}.".encode("ascii") + raw_body
    expected = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature_hex.strip().lower()):
        raise AuthError("Invalid relayer HMAC signature.")


def resolve_request_user(
    settings: Settings,
    init_data: str | None,
    demo_user_header: str | None,
) -> AuthenticatedUser:
    if init_data:
        return verify_telegram_init_data(
            init_data=init_data,
            bot_token=settings.bot_token,
            max_age_sec=settings.init_data_max_age_sec,
        )
    if settings.demo_mode:
        if demo_user_header and demo_user_header.strip().isdigit():
            uid = int(demo_user_header.strip())
            if uid == 777001:
                return AuthenticatedUser(tg_id=777001, username="demo_trader", first_name="Alex (Demo)", is_demo=True)
            if uid == 777002:
                return AuthenticatedUser(tg_id=777002, username="gift_whale", first_name="Whale", is_demo=True)
            if uid > 0:
                return AuthenticatedUser(tg_id=uid, username=f"user_{uid}", first_name=f"Trader {uid}", is_demo=True)
        return AuthenticatedUser(tg_id=777001, username="demo_trader", first_name="Alex (Demo)", is_demo=True)
    raise AuthError("Authentication required: provide valid X-Telegram-Init-Data.")
