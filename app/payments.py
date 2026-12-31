from __future__ import annotations

import hashlib
import hmac
import io
import logging
from typing import Any
from urllib.parse import quote

import httpx
import segno

from app.config import Settings

logger = logging.getLogger("mrkt.payments")


class PaymentError(Exception):
    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def generate_ton_transfer_uri(
    merchant_address: str,
    memo: str,
    amount_nano: int | None = None,
) -> tuple[str, str]:
    addr = merchant_address.strip()
    enc_memo = quote(memo.strip(), safe="")
    params = [f"text={enc_memo}"]
    if amount_nano is not None and amount_nano > 0:
        params.insert(0, f"amount={int(amount_nano)}")
    query = "&".join(params)
    return f"ton://transfer/{addr}?{query}", f"https://app.tonkeeper.com/transfer/{addr}?{query}"


def render_qr_svg(payload: str) -> bytes:
    qr = segno.make(payload, error="m")
    buf = io.BytesIO()
    qr.save(buf, kind="svg", scale=6, border=2, dark="#0B1120", light="#FFFFFF")
    return buf.getvalue()


def verify_cryptobot_signature(raw_body: bytes, signature_header: str, api_token: str) -> None:
    """Crypto Pay webhook HMAC-SHA256 verification: key = SHA256(api_token)."""
    if not api_token:
        raise PaymentError("CryptoBot webhook secret is not configured.", 503)
    if not signature_header:
        raise PaymentError("Missing Crypto-Pay-Api-Signature header.", 401)
    secret_key = hashlib.sha256(api_token.encode("utf-8")).digest()
    expected = hmac.new(secret_key, raw_body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature_header.strip().lower()):
        raise PaymentError("Invalid CryptoBot webhook signature.", 401)


def _format_ton_decimal(amount_nano: int) -> str:
    whole, frac = divmod(int(amount_nano), 1_000_000_000)
    if frac == 0:
        return str(whole)
    return f"{whole}.{str(frac).zfill(9).rstrip('0')}"


async def create_cryptobot_invoice(
    settings: Settings,
    amount_nano: int,
    payload_ref: str,
    description: str,
    client: httpx.AsyncClient,
) -> dict[str, Any]:
    if not settings.cryptobot_api_token:
        raise PaymentError("CRYPTOBOT_API_TOKEN is not configured on the server.", 503)
    amount_str = _format_ton_decimal(amount_nano)
    body = {
        "asset": "TON",
        "amount": amount_str,
        "description": description[:120],
        "payload": payload_ref,
        "expires_in": 3600,
    }
    try:
        resp = await client.post(
            f"{settings.cryptobot_api_url}/createInvoice",
            json=body,
            headers={"Crypto-Pay-API-Token": settings.cryptobot_api_token},
            follow_redirects=False,
        )
    except httpx.HTTPError as exc:
        raise PaymentError(f"CryptoBot API error ({type(exc).__name__}).", 502) from exc
    if resp.status_code != 200:
        raise PaymentError(f"CryptoBot API returned HTTP {resp.status_code}.", 502)
    data = resp.json()
    if not data.get("ok") or not isinstance(data.get("result"), dict):
        err = (data.get("error") or {}).get("name") or "API error"
        raise PaymentError(f"CryptoBot rejected invoice: {err}", 502)
    res = data["result"]
    return {
        "external_id": str(res["invoice_id"]),
        "pay_url": str(res.get("pay_url") or res.get("bot_invoice_url") or ""),
        "pay_amount_text": str(res.get("amount") or amount_str),
        "pay_currency": str(res.get("asset") or "TON"),
        "status": str(res.get("status") or "active"),
    }


async def check_cryptobot_invoice(
    settings: Settings,
    external_id: str,
    client: httpx.AsyncClient,
) -> str:
    if not settings.cryptobot_api_token:
        raise PaymentError("CRYPTOBOT_API_TOKEN is not configured on the server.", 503)
    try:
        resp = await client.get(
            f"{settings.cryptobot_api_url}/getInvoices",
            params={"invoice_ids": str(external_id)},
            headers={"Crypto-Pay-API-Token": settings.cryptobot_api_token},
            follow_redirects=False,
        )
    except httpx.HTTPError as exc:
        raise PaymentError(f"CryptoBot API error ({type(exc).__name__}).", 502) from exc
    if resp.status_code != 200:
        raise PaymentError(f"CryptoBot API returned HTTP {resp.status_code}.", 502)
    items = ((resp.json().get("result") or {}).get("items") or [])
    if not items:
        return "not_found"
    return str(items[0].get("status") or "active").lower()


async def create_telegram_stars_invoice_link(
    bot_token: str,
    title: str,
    description: str,
    payload_ref: str,
    stars_amount: int,
    client: httpx.AsyncClient,
) -> str:
    if not bot_token:
        raise PaymentError("BOT_TOKEN is required to generate Telegram Stars invoices.", 503)
    if stars_amount < 1 or stars_amount > 25_000:
        raise PaymentError("Stars amount must be between 1 and 25000.", 400)
    url = f"https://api.telegram.org/bot{bot_token}/createInvoiceLink"
    body = {
        "title": title[:32],
        "description": description[:255],
        "payload": payload_ref,
        "provider_token": "",
        "currency": "XTR",
        "prices": [{"label": title[:32], "amount": int(stars_amount)}],
    }
    try:
        resp = await client.post(url, json=body, follow_redirects=False)
    except httpx.HTTPError as exc:
        raise PaymentError(f"Telegram Bot API unreachable ({type(exc).__name__}).", 502) from exc
    if resp.status_code != 200:
        raise PaymentError(f"Telegram Bot API returned HTTP {resp.status_code}.", 502)
    data = resp.json()
    if not data.get("ok") or not data.get("result"):
        raise PaymentError(f"Telegram Stars error: {data.get('description', 'rejected')}", 502)
    return str(data["result"])


async def verify_telegram_channel_membership(
    bot_token: str,
    channel_username: str,
    user_tg_id: int,
    client: httpx.AsyncClient,
) -> bool:
    if not bot_token or not channel_username:
        return True
    chat_id = channel_username.strip()
    if not chat_id.startswith("@") and not chat_id.lstrip("-").isdigit():
        chat_id = "@" + chat_id
    url = f"https://api.telegram.org/bot{bot_token}/getChatMember"
    try:
        resp = await client.get(url, params={"chat_id": chat_id, "user_id": user_tg_id}, follow_redirects=False)
        if resp.status_code != 200:
            return False
        data = resp.json()
        if not data.get("ok"):
            return False
        result = data.get("result") or {}
        status = str(result.get("status") or "")
        if status in {"creator", "administrator", "member"}:
            return True
        if status == "restricted" and bool(result.get("is_member", False)):
            return True
        return False
    except httpx.HTTPError:
        return False


async def send_telegram_notification(
    bot_token: str,
    chat_id: int,
    text: str,
    client: httpx.AsyncClient | None = None,
) -> None:
    if not bot_token or chat_id <= 0:
        return
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    body = {"chat_id": int(chat_id), "text": text[:3900]}
    try:
        if client is not None:
            await client.post(url, json=body, follow_redirects=False)
        else:
            async with httpx.AsyncClient(timeout=httpx.Timeout(connect=3.0, read=5.0, write=3.0, pool=3.0)) as c:
                await c.post(url, json=body, follow_redirects=False)
    except Exception as exc:
        logger.debug("Telegram notification skipped chat=%s err=%s", chat_id, type(exc).__name__)
