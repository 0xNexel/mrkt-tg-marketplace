from __future__ import annotations

import asyncio
import logging

import httpx

from app.config import Settings
from app.db import Database, NANO
from app.payments import send_telegram_notification

logger = logging.getLogger("mrkt.workers")


async def run_settlement_tick(db: Database, settings: Settings, client: httpx.AsyncClient) -> dict[str, int]:
    auctions = await db.settle_expired_auctions()
    for a in auctions:
        if a.get("status") == "sold" and a.get("winner_tg_id"):
            await send_telegram_notification(
                settings.bot_token,
                int(a["winner_tg_id"]),
                f"Вы выиграли аукцион! Лот #{a['listing_id']} за {int(a['gross_nano']) / NANO:.2f} TON уже в My Gifts.",
                client,
            )

    giveaways = await db.draw_expired_giveaways()
    for gw in giveaways:
        if gw.get("status") == "drawn" and gw.get("winner_tg_id"):
            await send_telegram_notification(
                settings.bot_token,
                int(gw["winner_tg_id"]),
                f"Поздравляем! Вы победили в розыгрыше #{gw['giveaway_id']}. Подарок уже в вашем инвентаре My Gifts.",
                client,
            )

    expired_offers = await db.expire_stale_offers()
    for off in expired_offers:
        await send_telegram_notification(
            settings.bot_token,
            int(off["buyer_tg_id"]),
            f"Срок действия оффера #{off['offer_id']} истёк — {int(off['amount_nano']) / NANO:.2f} TON возвращены из эскроу.",
            client,
        )

    return {
        "auctions_settled": len(auctions),
        "giveaways_drawn": len(giveaways),
        "offers_expired": len(expired_offers),
    }


async def run_marketplace_worker_loop(
    db: Database,
    settings: Settings,
    stop_event: asyncio.Event,
    interval_sec: int = 15,
) -> None:
    timeout = httpx.Timeout(connect=5.0, read=10.0, write=5.0, pool=5.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        while not stop_event.is_set():
            try:
                counts = await run_settlement_tick(db, settings, client)
                if any(counts.values()):
                    logger.info("Settlement tick: %s", counts)
            except Exception as exc:
                logger.warning("Settlement tick failed: %s", type(exc).__name__)
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=max(5, interval_sec))
            except asyncio.TimeoutError:
                continue
