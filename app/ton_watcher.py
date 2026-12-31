from __future__ import annotations

import asyncio
import logging
import re

import httpx

from app.config import Settings
from app.db import Database

logger = logging.getLogger("mrkt.ton_watcher")
MEMO_USER_RE = re.compile(r"MRKT-(\d+)", re.IGNORECASE)


def parse_memo_user_id(comment: str) -> int | None:
    if not comment:
        return None
    m = MEMO_USER_RE.search(comment.strip())
    if not m:
        return None
    uid = int(m.group(1))
    return uid if uid > 0 else None


async def poll_ton_deposits_once(db: Database, settings: Settings, client: httpx.AsyncClient) -> int:
    if not settings.merchant_ton_address:
        return 0
    headers: dict[str, str] = {}
    if settings.tonapi_key:
        headers["Authorization"] = f"Bearer {settings.tonapi_key}"
    url = f"{settings.tonapi_url}/v2/blockchain/accounts/{settings.merchant_ton_address}/transactions?limit=25"
    resp = await client.get(url, headers=headers)
    resp.raise_for_status()
    payload = resp.json()
    credited = 0
    for tx in payload.get("transactions", []):
        if not tx.get("success", False):
            continue
        in_msg = tx.get("in_msg") or {}
        value = int(in_msg.get("value") or 0)
        if value <= 0:
            continue
        decoded = in_msg.get("decoded_body") or {}
        comment = str(decoded.get("text") or in_msg.get("message") or "")
        user_id = parse_memo_user_id(comment)
        if not user_id:
            continue
        tx_hash = str(tx.get("hash") or "").strip()
        if not tx_hash:
            continue
        res = await db.credit_ton_deposit_atomic(tx_hash, user_id, value, memo=comment)
        if res.get("credited"):
            credited += 1
            logger.info("Credited TON deposit user=%s amount_nano=%s tx=%s", user_id, value, tx_hash[:16])
    return credited


async def run_ton_watcher_loop(db: Database, settings: Settings, stop_event: asyncio.Event) -> None:
    timeout = httpx.Timeout(connect=5.0, read=10.0, write=5.0, pool=5.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        while not stop_event.is_set():
            try:
                await poll_ton_deposits_once(db, settings, client)
            except Exception as exc:
                logger.warning("TON watcher poll failed: %s", type(exc).__name__)
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=settings.ton_poll_interval_sec)
            except asyncio.TimeoutError:
                continue
