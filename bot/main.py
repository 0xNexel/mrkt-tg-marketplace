from __future__ import annotations

import asyncio
import logging

import httpx
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message, PreCheckoutQuery, WebAppInfo

from app.auth import AuthenticatedUser
from app.config import Settings
from app.db import Database, MarketError, NANO
from app.nft_parser import ParserError, fetch_tme_nft

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("mrkt.bot")


async def run_bot() -> None:
    cfg = Settings.from_env()
    if not cfg.bot_token:
        raise RuntimeError("BOT_TOKEN is required to run the Telegram bot.")

    db = Database(
        path=cfg.database_path,
        fee_bps=cfg.market_fee_bps,
        ref_share_bps=cfg.referral_fee_share_bps,
        min_withdraw_nano=cfg.min_withdraw_ton_nano,
    )
    await db.connect(seed_demo=cfg.demo_mode)

    bot = Bot(token=cfg.bot_token)
    dp = Dispatcher()

    def webapp_kb() -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="Открыть MRKT", web_app=WebAppInfo(url=cfg.webapp_url))]
            ]
        )

    @dp.message(CommandStart())
    async def cmd_start(msg: Message) -> None:
        if not msg.from_user:
            return
        args = (msg.text or "").split(maxsplit=1)
        ref_code: str | None = None
        if len(args) > 1 and args[1].startswith("ref_"):
            ref_code = args[1][4:].strip()
        user = await db.ensure_user(
            AuthenticatedUser(
                tg_id=msg.from_user.id,
                username=msg.from_user.username or "",
                first_name=msg.from_user.first_name or "",
            ),
            ref_code=ref_code,
        )
        await msg.answer(
            "Добро пожаловать в MRKT — маркетплейс Telegram NFT Gifts на TON.\n\n"
            f"Доступно: {user['balance_nano'] / NANO:.2f} TON\n"
            f"В эскроу (офферы/ставки): {user['frozen_nano'] / NANO:.2f} TON\n\n"
            "Команды:\n"
            "/balance — баланс и инвентарь\n"
            "/deposit — пополнение TON / Memo\n"
            "/parse <t.me/nft/PlushPepe-1> — живой парсер NFT",
            reply_markup=webapp_kb(),
        )

    @dp.message(Command("balance"))
    async def cmd_balance(msg: Message) -> None:
        if not msg.from_user:
            return
        profile = await db.get_user_profile(msg.from_user.id)
        await msg.answer(
            f"Баланс: {profile['balance_nano'] / NANO:.2f} TON\n"
            f"В эскроу: {profile['frozen_nano'] / NANO:.2f} TON\n"
            f"Реф. доход: {profile['ref_earned_nano'] / NANO:.2f} TON\n"
            f"Подарков в инвентаре: {len(profile['gifts'])}",
            reply_markup=webapp_kb(),
        )

    @dp.message(Command("deposit"))
    async def cmd_deposit(msg: Message) -> None:
        if not msg.from_user:
            return
        addr = cfg.merchant_ton_address or "Не настроен (MERCHANT_TON_ADDRESS)"
        await msg.answer(
            "Пополнение баланса TON:\n\n"
            f"Адрес: {addr}\n"
            f"Memo (обязательно!): MRKT-{msg.from_user.id}\n\n"
            "Также доступны пополнение через CryptoBot и Telegram Stars внутри Mini App.",
            reply_markup=webapp_kb(),
        )

    @dp.message(Command("parse"))
    async def cmd_parse(msg: Message) -> None:
        parts = (msg.text or "").split(maxsplit=1)
        if len(parts) < 2:
            await msg.answer("Использование: /parse https://t.me/nft/PlushPepe-1")
            return
        timeout = httpx.Timeout(connect=5.0, read=10.0, write=5.0, pool=5.0)
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                nft = await fetch_tme_nft(parts[1].strip(), client)
        except ParserError as exc:
            await msg.answer(f"Ошибка парсера: {exc.message}")
            return
        caption = (
            f"{nft.title}\n"
            f"Model: {nft.model} ({nft.model_rarity_bps / 100:.1f}%)\n"
            f"Backdrop: {nft.backdrop} ({nft.backdrop_rarity_bps / 100:.1f}%)\n"
            f"Symbol: {nft.symbol} ({nft.symbol_rarity_bps / 100:.1f}%)\n"
            f"Owner: {nft.owner_name or 'Hidden'}\n"
            f"Issued: {nft.issued}/{nft.supply}\n"
            f"{nft.tme_url}"
        )
        if nft.image_url:
            await msg.answer_photo(photo=nft.image_url, caption=caption, reply_markup=webapp_kb())
        else:
            await msg.answer(caption, reply_markup=webapp_kb())

    @dp.pre_checkout_query()
    async def on_pre_checkout(query: PreCheckoutQuery) -> None:
        payload = query.invoice_payload or ""
        if not payload.startswith("mrkt_stars:"):
            await query.answer(ok=False, error_message="Unknown invoice payload.")
            return
        parts = payload.split(":")
        if len(parts) != 4:
            await query.answer(ok=False, error_message="Malformed invoice payload.")
            return
        ext_id = parts[1]
        inv = await db.get_deposit_invoice_by_external("stars", ext_id)
        if not inv or inv["status"] != "pending" or int(inv["user_tg_id"]) != int(query.from_user.id):
            await query.answer(ok=False, error_message="Invoice expired or not found.")
            return
        await query.answer(ok=True)

    @dp.message(F.successful_payment)
    async def on_successful_payment(msg: Message) -> None:
        if not msg.from_user or not msg.successful_payment:
            return
        sp = msg.successful_payment
        payload = sp.invoice_payload or ""
        if not payload.startswith("mrkt_stars:"):
            return
        parts = payload.split(":")
        if len(parts) != 4:
            return
        ext_id = parts[1]
        stars_expected = int(parts[3])
        if sp.currency != "XTR" or int(sp.total_amount) != stars_expected:
            logger.warning("Stars mismatch user=%s expected=%s got=%s", msg.from_user.id, stars_expected, sp.total_amount)
            return
        expected_nano = stars_expected * cfg.stars_to_nanoton_rate
        res = await db.settle_deposit_invoice_atomic("stars", ext_id, expected_amount_nano=expected_nano)
        if res.get("credited"):
            await msg.answer(
                f"Оплата {sp.total_amount} Stars получена!\n"
                f"Зачислено: {expected_nano / NANO:.2f} TON",
                reply_markup=webapp_kb(),
            )

    @dp.message(Command("admin_stats"))
    async def cmd_admin_stats(msg: Message) -> None:
        if not msg.from_user or msg.from_user.id not in cfg.admin_ids:
            return
        st = await db.get_admin_stats()
        await msg.answer(
            "Статистика MRKT:\n"
            f"Пользователи: {st['users_count']}\n"
            f"Подарки: {st['gifts_count']}\n"
            f"Активные лоты: {st['active_listings']}\n"
            f"Открытые офферы: {st['open_offers']}\n"
            f"Розыгрыши: {st['active_giveaways']}\n"
            f"Заявки на вывод TON: {st['pending_withdrawals']}\n"
            f"Оборот: {st['total_volume_nano'] / NANO:.2f} TON\n"
            f"Инвойс-депозиты: {st['total_invoice_deposits_nano'] / NANO:.2f} TON"
        )

    @dp.message(Command("withdrawals"))
    async def cmd_withdrawals(msg: Message) -> None:
        if not msg.from_user or msg.from_user.id not in cfg.admin_ids:
            return
        rows = await db.list_pending_withdrawals()
        if not rows:
            await msg.answer("Нет заявок на вывод TON.")
            return
        lines = [
            f"#{r['id']} | user {r['user_tg_id']} | {r['amount_nano'] / NANO:.2f} TON | {r['to_address'][:14]}..."
            for r in rows[:20]
        ]
        await msg.answer("Ожидают вывода:\n" + "\n".join(lines) + "\n\n/approve_withdraw <id>\n/reject_withdraw <id>")

    @dp.message(Command("approve_withdraw"))
    async def cmd_approve_withdraw(msg: Message) -> None:
        if not msg.from_user or msg.from_user.id not in cfg.admin_ids:
            return
        parts = (msg.text or "").split()
        if len(parts) != 2 or not parts[1].isdigit():
            await msg.answer("Использование: /approve_withdraw <id>")
            return
        try:
            res = await db.process_withdrawal_atomic(int(parts[1]), "sent")
            await msg.answer(f"Подтверждён вывод #{res['withdrawal_id']} ({res['amount_nano'] / NANO:.2f} TON).")
        except MarketError as exc:
            await msg.answer(f"Ошибка: {exc.message}")

    @dp.message(Command("reject_withdraw"))
    async def cmd_reject_withdraw(msg: Message) -> None:
        if not msg.from_user or msg.from_user.id not in cfg.admin_ids:
            return
        parts = (msg.text or "").split()
        if len(parts) != 2 or not parts[1].isdigit():
            await msg.answer("Использование: /reject_withdraw <id>")
            return
        try:
            res = await db.process_withdrawal_atomic(int(parts[1]), "failed")
            await msg.answer(f"Отклонён вывод #{res['withdrawal_id']} — {res['amount_nano'] / NANO:.2f} TON возвращены.")
        except MarketError as exc:
            await msg.answer(f"Ошибка: {exc.message}")

    @dp.message(Command("credit_ton"), F.text)
    async def cmd_credit_ton(msg: Message) -> None:
        if not msg.from_user or msg.from_user.id not in cfg.admin_ids:
            return
        parts = (msg.text or "").split()
        if len(parts) != 4 or not parts[1].isdigit() or not parts[2].isdigit():
            await msg.answer("Использование: /credit_ton <tg_id> <amount_nano> <tx_hash>")
            return
        res = await db.credit_ton_deposit_atomic(
            tx_hash=parts[3],
            user_tg_id=int(parts[1]),
            amount_nano=int(parts[2]),
            memo="manual_admin",
        )
        await msg.answer(f"Результат: {res}")

    try:
        logger.info("Starting MRKT bot...")
        await dp.start_polling(bot)
    finally:
        await db.close()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(run_bot())
