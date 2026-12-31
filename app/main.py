from __future__ import annotations

import asyncio
import json
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

import httpx
from fastapi import Depends, FastAPI, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from app.auth import AuthError, AuthenticatedUser, resolve_request_user, verify_relayer_hmac
from app.config import Settings
from app.db import Database, MarketError, NANO, SEED_COLLECTIONS
from app.nft_parser import (
    ParserError,
    RateCache,
    fetch_tme_nft,
    fetch_tonapi_collection_items,
    fetch_tonapi_wallet_nfts,
    sync_live_catalog_startup,
)
from app.payments import (
    PaymentError,
    check_cryptobot_invoice,
    create_cryptobot_invoice,
    create_telegram_stars_invoice_link,
    generate_ton_transfer_uri,
    render_qr_svg,
    verify_cryptobot_signature,
    verify_telegram_channel_membership,
)
from app.ton_watcher import poll_ton_deposits_once, run_ton_watcher_loop
from app.workers import run_marketplace_worker_loop

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

CSP_HEADER = (
    "default-src 'self'; "
    "script-src 'self' https://telegram.org; "
    "style-src 'self'; "
    "img-src 'self' data: https://t.me https://*.telegram.org https://*.telesco.pe https://cache.tonkeeper.com; "
    "connect-src 'self'; "
    "frame-ancestors 'self' https://web.telegram.org https://*.telegram.org; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'"
)


class BuyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    listing_id: int = Field(gt=0)


class SweepRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    listing_ids: list[int] = Field(min_length=1, max_length=25)


class CreateListingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    gift_id: int = Field(gt=0)
    kind: str = Field(pattern="^(fixed|auction)$")
    price_nano: int = Field(gt=0)
    duration_hours: int = Field(default=24, ge=1, le=168)


class CreateOfferRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    gift_id: int = Field(gt=0)
    amount_nano: int = Field(gt=0)


class PlaceBidRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amount_nano: int = Field(gt=0)


class CreateGiveawayRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    gift_id: int = Field(gt=0)
    title: str = Field(min_length=2, max_length=80)
    channel_username: str = Field(default="", max_length=64)
    duration_hours: int = Field(default=24, ge=1, le=336)
    min_volume_nano: int = Field(default=0, ge=0)
    max_participants: int = Field(default=0, ge=0, le=100_000)


class WithdrawTonRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    to_address: str = Field(min_length=10, max_length=128)
    amount_nano: int = Field(gt=0)


class RelayerDepositRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    external_id: str = Field(min_length=3, max_length=128)
    user_tg_id: int = Field(gt=0)
    collection_slug: str = Field(min_length=2, max_length=64, pattern=r"^[a-z0-9-]+$")
    gift_number: int = Field(gt=0)
    model: str = Field(min_length=1, max_length=64)
    backdrop: str = Field(default="Onyx Black", max_length=64)
    symbol: str = Field(default="Star", max_length=64)


class ParserPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=4, max_length=160)


class ParserImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=4, max_length=160)
    list_price_nano: int | None = Field(default=None, ge=100_000_000)


class ParserSyncRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    collection_slug: str = Field(default="all", min_length=2, max_length=64, pattern=r"^[a-z0-9-]+$")
    limit: int = Field(default=6, ge=1, le=20)
    import_new: bool = Field(default=False)


class CryptoBotInvoiceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amount_nano: int = Field(ge=100_000_000, le=100_000 * NANO)


class StarsInvoiceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stars_amount: int = Field(ge=1, le=25_000)


class AdminWithdrawalStatusRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: str = Field(pattern="^(sent|failed)$")


def create_app(settings: Settings | None = None, db: Database | None = None) -> FastAPI:
    cfg = settings or Settings.from_env()
    database = db or Database(
        path=cfg.database_path,
        fee_bps=cfg.market_fee_bps,
        ref_share_bps=cfg.referral_fee_share_bps,
        min_withdraw_nano=cfg.min_withdraw_ton_nano,
    )
    rate_cache = RateCache(ttl_sec=60)

    def _http_client() -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=httpx.Timeout(connect=5.0, read=10.0, write=5.0, pool=5.0))

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        await database.connect(seed_demo=cfg.demo_mode)
        stop_event = asyncio.Event()
        bg_tasks: list[asyncio.Task[None]] = []
        bg_tasks.append(asyncio.create_task(run_marketplace_worker_loop(database, cfg, stop_event, interval_sec=15)))
        if cfg.merchant_ton_address and not cfg.demo_mode:
            bg_tasks.append(asyncio.create_task(run_ton_watcher_loop(database, cfg, stop_event)))
        if cfg.enable_live_sync:
            bg_tasks.append(asyncio.create_task(sync_live_catalog_startup(database, cfg, rate_cache)))
        try:
            yield
        finally:
            stop_event.set()
            for task in bg_tasks:
                task.cancel()
            for task in bg_tasks:
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
            await database.close()

    app = FastAPI(title="MRKT Telegram Gifts Marketplace", version="2.0.0", lifespan=lifespan)
    app.state.settings = cfg
    app.state.db = database
    app.state.rate_cache = rate_cache

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Content-Security-Policy"] = CSP_HEADER
        if request.url.path == "/" or request.url.path.startswith("/api/") or request.url.path.startswith("/static/"):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.exception_handler(MarketError)
    async def market_error_handler(_req: Request, exc: MarketError):
        return JSONResponse(status_code=exc.status_code, content={"error": exc.message})

    @app.exception_handler(ParserError)
    async def parser_error_handler(_req: Request, exc: ParserError):
        return JSONResponse(status_code=exc.status_code, content={"error": exc.message})

    @app.exception_handler(PaymentError)
    async def payment_error_handler(_req: Request, exc: PaymentError):
        return JSONResponse(status_code=exc.status_code, content={"error": exc.message})

    @app.exception_handler(AuthError)
    async def auth_error_handler(_req: Request, exc: AuthError):
        return JSONResponse(status_code=401, content={"error": str(exc)})

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(_req: Request, _exc: RequestValidationError):
        return JSONResponse(status_code=422, content={"error": "Invalid request payload."})

    async def current_user(
        x_telegram_init_data: str | None = Header(default=None),
        x_demo_user: str | None = Header(default=None),
    ) -> AuthenticatedUser:
        u = resolve_request_user(cfg, x_telegram_init_data, x_demo_user)
        await database.ensure_user(u)
        return u

    def require_admin_or_demo(user: AuthenticatedUser) -> bool:
        return cfg.demo_mode or (user.tg_id in cfg.admin_ids)

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok", "demo_mode": cfg.demo_mode, "version": "2.0.0"}

    @app.get("/readyz")
    async def readyz():
        ok = await database.ping()
        if not ok:
            return JSONResponse(status_code=503, content={"status": "db_unavailable"})
        return {"status": "ready"}

    @app.get("/api/config")
    async def api_config():
        return {
            "demo_mode": cfg.demo_mode,
            "market_fee_bps": cfg.market_fee_bps,
            "referral_fee_share_bps": cfg.referral_fee_share_bps,
            "min_withdraw_ton_nano": cfg.min_withdraw_ton_nano,
            "stars_to_nanoton_rate": cfg.stars_to_nanoton_rate,
            "bot_username": cfg.bot_username,
            "ton_configured": bool(cfg.merchant_ton_address),
            "cryptobot_configured": bool(cfg.cryptobot_api_token),
            "stars_configured": bool(cfg.bot_token),
            "channel_gate_active": bool(cfg.bot_token),
        }

    @app.get("/api/rates")
    async def api_rates():
        return await rate_cache.get_ton_usd(cfg)

    @app.get("/api/me")
    async def api_me(user: AuthenticatedUser = Depends(current_user)):
        profile = await database.get_user_profile(user.tg_id)
        profile["ref_link"] = f"https://t.me/{cfg.bot_username}?start=ref_{profile['ref_code']}"
        profile["demo_mode"] = cfg.demo_mode
        profile["is_admin"] = require_admin_or_demo(user)
        return profile

    @app.get("/api/collections")
    async def api_collections():
        return {"items": await database.list_collections()}

    @app.get("/api/collections/{slug}/history")
    async def api_collection_history(slug: str, limit: int = Query(default=12, ge=2, le=50)):
        return {"items": await database.get_collection_sales_history(slug, limit=limit)}

    @app.get("/api/market")
    async def api_market(
        collection: str | None = Query(default=None),
        kind: str | None = Query(default=None),
        backdrop: str | None = Query(default=None),
        search: str | None = Query(default=None),
        sort: str = Query(default="rarity"),
    ):
        items = await database.list_market(collection=collection, kind=kind, backdrop=backdrop, search=search, sort=sort)
        return {"items": items}

    @app.get("/api/gifts/{gift_id}")
    async def api_gift_detail(gift_id: int):
        return await database.get_gift_detail(gift_id)

    @app.post("/api/buy")
    async def api_buy(payload: BuyRequest, user: AuthenticatedUser = Depends(current_user)):
        return await database.buy_listing_atomic(user.tg_id, payload.listing_id)

    @app.post("/api/cart/sweep")
    async def api_cart_sweep(payload: SweepRequest, user: AuthenticatedUser = Depends(current_user)):
        return await database.sweep_cart_atomic(user.tg_id, payload.listing_ids)

    @app.post("/api/listings")
    async def api_create_listing(payload: CreateListingRequest, user: AuthenticatedUser = Depends(current_user)):
        return await database.create_listing_atomic(
            seller_tg_id=user.tg_id,
            gift_id=payload.gift_id,
            kind=payload.kind,
            price_nano=payload.price_nano,
            duration_hours=payload.duration_hours,
        )

    @app.delete("/api/listings/{listing_id}")
    async def api_cancel_listing(listing_id: int, user: AuthenticatedUser = Depends(current_user)):
        return await database.cancel_listing_atomic(user.tg_id, listing_id)

    @app.get("/api/offers")
    async def api_offers(user: AuthenticatedUser = Depends(current_user)):
        return await database.list_user_offers(user.tg_id)

    @app.post("/api/offers")
    async def api_create_offer(payload: CreateOfferRequest, user: AuthenticatedUser = Depends(current_user)):
        return await database.create_offer_atomic(
            user.tg_id,
            payload.gift_id,
            payload.amount_nano,
            ttl_hours=cfg.offer_ttl_hours,
        )

    @app.post("/api/offers/{offer_id}/accept")
    async def api_accept_offer(offer_id: int, user: AuthenticatedUser = Depends(current_user)):
        return await database.accept_offer_atomic(user.tg_id, offer_id)

    @app.post("/api/offers/{offer_id}/close")
    async def api_close_offer(offer_id: int, user: AuthenticatedUser = Depends(current_user)):
        return await database.cancel_or_decline_offer_atomic(user.tg_id, offer_id)

    @app.post("/api/auctions/{listing_id}/bid")
    async def api_place_bid(listing_id: int, payload: PlaceBidRequest, user: AuthenticatedUser = Depends(current_user)):
        return await database.place_auction_bid_atomic(user.tg_id, listing_id, payload.amount_nano)

    @app.post("/api/auctions/{listing_id}/finalize")
    async def api_finalize_auction(listing_id: int, user: AuthenticatedUser = Depends(current_user)):
        return await database.finalize_auction_atomic(user.tg_id, listing_id, force_end=False)

    @app.get("/api/giveaways")
    async def api_giveaways(
        x_telegram_init_data: str | None = Header(default=None),
        x_demo_user: str | None = Header(default=None),
    ):
        viewer_id: int | None = None
        try:
            u = resolve_request_user(cfg, x_telegram_init_data, x_demo_user)
            viewer_id = u.tg_id
        except AuthError:
            pass
        return {"items": await database.list_giveaways(viewer_tg_id=viewer_id)}

    @app.post("/api/giveaways")
    async def api_create_giveaway(payload: CreateGiveawayRequest, user: AuthenticatedUser = Depends(current_user)):
        return await database.create_giveaway_atomic(
            creator_tg_id=user.tg_id,
            gift_id=payload.gift_id,
            title=payload.title,
            channel_username=payload.channel_username,
            duration_hours=payload.duration_hours,
            min_volume_nano=payload.min_volume_nano,
            max_participants=payload.max_participants,
        )

    @app.post("/api/giveaways/{giveaway_id}/join")
    async def api_join_giveaway(giveaway_id: int, user: AuthenticatedUser = Depends(current_user)):
        gw = await database.get_giveaway(giveaway_id)
        if gw["channel_username"] and cfg.bot_token:
            async with _http_client() as client:
                is_member = await verify_telegram_channel_membership(
                    cfg.bot_token,
                    gw["channel_username"],
                    user.tg_id,
                    client,
                )
            if not is_member:
                raise MarketError(f"Subscribe to {gw['channel_username']} first to join.", 403)
        return await database.join_giveaway_atomic(user.tg_id, giveaway_id)

    @app.post("/api/giveaways/{giveaway_id}/draw")
    async def api_draw_giveaway(giveaway_id: int, user: AuthenticatedUser = Depends(current_user)):
        return await database.draw_giveaway_atomic(user.tg_id, giveaway_id)

    @app.get("/api/activity")
    async def api_activity(event_type: str = Query(default="all"), limit: int = Query(default=40, ge=1, le=100)):
        return {"items": await database.list_activity(event_type=event_type, limit=limit)}

    # ---- Real Dual-Source NFT Parser & TON Scanner ----

    @app.post("/api/parser/preview-tme")
    async def api_parser_preview_tme(payload: ParserPreviewRequest):
        async with _http_client() as client:
            nft = await fetch_tme_nft(payload.url, client)
        return nft.to_dict()

    @app.post("/api/parser/import-tme")
    async def api_parser_import_tme(payload: ParserImportRequest, user: AuthenticatedUser = Depends(current_user)):
        if not require_admin_or_demo(user):
            return JSONResponse(status_code=403, content={"error": "Admin access required in production."})
        async with _http_client() as client:
            nft = await fetch_tme_nft(payload.url, client)
        res = await database.upsert_parsed_gift_atomic(
            owner_tg_id=user.tg_id,
            collection_slug=nft.collection_slug,
            collection_name=nft.collection_name,
            tme_slug=nft.tme_slug,
            gift_number=nft.gift_number,
            model=nft.model,
            model_rarity_bps=nft.model_rarity_bps,
            backdrop=nft.backdrop,
            backdrop_rarity_bps=nft.backdrop_rarity_bps,
            symbol=nft.symbol,
            symbol_rarity_bps=nft.symbol_rarity_bps,
            image_url=nft.image_url,
            tme_url=nft.tme_url,
            nft_address=nft.nft_address,
            onchain_owner=nft.onchain_owner,
            supply=nft.supply,
            source="tme",
            list_price_nano=payload.list_price_nano,
        )
        return {"gift": nft.to_dict(), **res}

    @app.post("/api/parser/sync-collection")
    async def api_parser_sync_collection(payload: ParserSyncRequest, user: AuthenticatedUser = Depends(current_user)):
        if not require_admin_or_demo(user):
            return JSONResponse(status_code=403, content={"error": "Admin access required in production."})
        targets = (
            SEED_COLLECTIONS
            if payload.collection_slug == "all"
            else [row for row in SEED_COLLECTIONS if row[0] == payload.collection_slug]
        )
        if not targets:
            raise MarketError("Unknown collection slug.", 404)
        updated_art = 0
        imported = 0
        details: list[dict[str, object]] = []
        async with _http_client() as client:
            for slug, name, _icon, _supply, _order, tme_slug, contract in targets:
                items = await fetch_tonapi_collection_items(slug, contract, tme_slug, cfg, client, limit=payload.limit)
                art_cnt = await database.enrich_collection_artwork(slug, [i.to_dict() for i in items])
                updated_art += art_cnt
                imp_cnt = 0
                if payload.import_new:
                    for it in items:
                        r = await database.upsert_parsed_gift_atomic(
                            owner_tg_id=user.tg_id,
                            collection_slug=it.collection_slug,
                            collection_name=it.collection_name,
                            tme_slug=it.tme_slug,
                            gift_number=it.gift_number,
                            model=it.model,
                            model_rarity_bps=it.model_rarity_bps,
                            backdrop=it.backdrop,
                            backdrop_rarity_bps=it.backdrop_rarity_bps,
                            symbol=it.symbol,
                            symbol_rarity_bps=it.symbol_rarity_bps,
                            image_url=it.image_url,
                            tme_url=it.tme_url,
                            nft_address=it.nft_address,
                            onchain_owner=it.onchain_owner,
                            supply=it.supply,
                            source="tonapi",
                            list_price_nano=it.sale_price_nano if it.sale_price_nano >= 100_000_000 else None,
                        )
                        if r.get("created"):
                            imp_cnt += 1
                    imported += imp_cnt
                details.append({"slug": slug, "name": name, "fetched": len(items), "artwork_updated": art_cnt, "imported": imp_cnt})
        return {"collections": details, "artwork_updated": updated_art, "imported": imported}

    @app.get("/api/parser/wallet-nfts")
    async def api_parser_wallet_nfts(address: str = Query(min_length=10, max_length=128)):
        async with _http_client() as client:
            items = await fetch_tonapi_wallet_nfts(address, cfg, client, limit=30)
        return {"address": address.strip(), "count": len(items), "items": items}

    # ---- Multi-Rail Wallet: TON Direct + QR / CryptoBot / Telegram Stars / History ----

    @app.get("/api/wallet/deposit-info")
    async def api_deposit_info(
        amount_nano: int = Query(default=5_000_000_000, ge=0, le=100_000 * NANO),
        user: AuthenticatedUser = Depends(current_user),
    ):
        addr = cfg.merchant_ton_address or "MERCHANT_TON_ADDRESS_NOT_SET"
        memo = f"MRKT-{user.tg_id}"
        ton_uri, tonkeeper_url = generate_ton_transfer_uri(addr, memo, amount_nano if amount_nano > 0 else None)
        return {
            "address": addr,
            "memo": memo,
            "ton_uri": ton_uri,
            "tonkeeper_url": tonkeeper_url,
            "min_withdraw_ton_nano": cfg.min_withdraw_ton_nano,
            "configured": bool(cfg.merchant_ton_address),
            "cryptobot_configured": bool(cfg.cryptobot_api_token),
            "stars_configured": bool(cfg.bot_token),
            "stars_to_nanoton_rate": cfg.stars_to_nanoton_rate,
        }

    @app.get("/api/wallet/deposit-qr")
    async def api_deposit_qr(
        amount_nano: int = Query(default=5_000_000_000, ge=0, le=100_000 * NANO),
        user: AuthenticatedUser = Depends(current_user),
    ):
        addr = cfg.merchant_ton_address or "MERCHANT_TON_ADDRESS_NOT_SET"
        memo = f"MRKT-{user.tg_id}"
        ton_uri, _tk = generate_ton_transfer_uri(addr, memo, amount_nano if amount_nano > 0 else None)
        svg_bytes = render_qr_svg(ton_uri)
        return Response(content=svg_bytes, media_type="image/svg+xml", headers={"Cache-Control": "no-store"})

    @app.post("/api/wallet/check-ton")
    async def api_check_ton(user: AuthenticatedUser = Depends(current_user)):
        if not cfg.merchant_ton_address:
            return {"configured": False, "credited": 0, "message": "MERCHANT_TON_ADDRESS is not configured."}
        async with _http_client() as client:
            credited = await poll_ton_deposits_once(database, cfg, client)
        return {"configured": True, "credited": credited, "user_tg_id": user.tg_id}

    @app.post("/api/wallet/cryptobot/invoice")
    async def api_cryptobot_create(payload: CryptoBotInvoiceRequest, user: AuthenticatedUser = Depends(current_user)):
        payload_ref = f"mrkt_cb:{user.tg_id}:{payload.amount_nano}:{secrets.token_hex(4)}"
        async with _http_client() as client:
            inv = await create_cryptobot_invoice(
                cfg,
                payload.amount_nano,
                payload_ref,
                f"MRKT balance top-up for {user.tg_id}",
                client,
            )
        return await database.create_deposit_invoice_atomic(
            provider="cryptobot",
            external_id=inv["external_id"],
            user_tg_id=user.tg_id,
            amount_nano=payload.amount_nano,
            pay_amount_text=inv["pay_amount_text"],
            pay_currency=inv["pay_currency"],
            pay_url=inv["pay_url"],
        )

    @app.post("/api/wallet/cryptobot/check/{invoice_id}")
    async def api_cryptobot_check(invoice_id: int, user: AuthenticatedUser = Depends(current_user)):
        inv = await database.get_deposit_invoice(invoice_id, user_tg_id=user.tg_id)
        if not inv or inv["provider"] != "cryptobot":
            raise MarketError("Invoice not found.", 404)
        if inv["status"] == "paid":
            return {"status": "paid", "credited": False, "duplicate": True}
        async with _http_client() as client:
            remote_status = await check_cryptobot_invoice(cfg, inv["external_id"], client)
        if remote_status == "paid":
            res = await database.settle_deposit_invoice_atomic("cryptobot", inv["external_id"])
            return {"status": "paid", **res}
        return {"status": remote_status, "credited": False}

    @app.post("/api/webhooks/cryptobot")
    async def api_webhook_cryptobot(
        request: Request,
        crypto_pay_api_signature: str = Header(default=""),
    ):
        raw = await request.body()
        verify_cryptobot_signature(raw, crypto_pay_api_signature, cfg.cryptobot_api_token)
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return JSONResponse(status_code=400, content={"error": "Malformed JSON payload."})
        if body.get("update_type") != "invoice_paid":
            return {"ok": True, "ignored": True}
        inv_obj = body.get("payload") or {}
        ext_id = str(inv_obj.get("invoice_id") or "").strip()
        if not ext_id or str(inv_obj.get("status") or "").lower() != "paid":
            return JSONResponse(status_code=400, content={"error": "Invalid paid invoice payload."})
        res = await database.settle_deposit_invoice_atomic("cryptobot", ext_id)
        return {"ok": True, **res}

    @app.post("/api/wallet/stars/invoice")
    async def api_stars_create(payload: StarsInvoiceRequest, user: AuthenticatedUser = Depends(current_user)):
        ext_id = f"st_{secrets.token_hex(8)}"
        amount_nano = int(payload.stars_amount) * cfg.stars_to_nanoton_rate
        payload_ref = f"mrkt_stars:{ext_id}:{user.tg_id}:{int(payload.stars_amount)}"
        async with _http_client() as client:
            pay_url = await create_telegram_stars_invoice_link(
                cfg.bot_token,
                "MRKT Balance Top-Up",
                f"Add {amount_nano / NANO:.2f} TON to your MRKT wallet",
                payload_ref,
                int(payload.stars_amount),
                client,
            )
        return await database.create_deposit_invoice_atomic(
            provider="stars",
            external_id=ext_id,
            user_tg_id=user.tg_id,
            amount_nano=amount_nano,
            pay_amount_text=str(int(payload.stars_amount)),
            pay_currency="XTR",
            pay_url=pay_url,
        )

    @app.get("/api/wallet/transactions")
    async def api_wallet_transactions(user: AuthenticatedUser = Depends(current_user)):
        return {"items": await database.list_user_wallet_transactions(user.tg_id, limit=30)}

    @app.post("/api/wallet/withdraw")
    async def api_withdraw(payload: WithdrawTonRequest, user: AuthenticatedUser = Depends(current_user)):
        return await database.request_ton_withdrawal_atomic(user.tg_id, payload.to_address, payload.amount_nano)

    @app.post("/api/wallet/demo-faucet")
    async def api_demo_faucet(user: AuthenticatedUser = Depends(current_user)):
        if not (cfg.demo_mode and cfg.enable_demo_faucet):
            return JSONResponse(status_code=403, content={"error": "Demo faucet is disabled."})
        return await database.credit_ton_deposit_atomic(
            tx_hash=f"demo_faucet_{secrets.token_hex(12)}",
            user_tg_id=user.tg_id,
            amount_nano=cfg.demo_faucet_ton_nano,
            memo=f"MRKT-{user.tg_id}",
        )

    @app.post("/api/gifts/{gift_id}/withdraw")
    async def api_gift_withdraw(gift_id: int, user: AuthenticatedUser = Depends(current_user)):
        return await database.request_gift_withdraw_atomic(user.tg_id, gift_id)

    @app.post("/api/internal/relayer/deposit")
    async def api_relayer_deposit(
        request: Request,
        x_relayer_signature: str = Header(default=""),
        x_relayer_timestamp: str = Header(default=""),
    ):
        raw = await request.body()
        verify_relayer_hmac(raw, x_relayer_signature, x_relayer_timestamp, cfg.relayer_hmac_secret)
        payload = RelayerDepositRequest.model_validate_json(raw)
        return await database.credit_relayer_gift_deposit_atomic(
            external_id=payload.external_id,
            user_tg_id=payload.user_tg_id,
            collection_slug=payload.collection_slug,
            gift_number=payload.gift_number,
            model=payload.model,
            backdrop=payload.backdrop,
            symbol=payload.symbol,
        )

    # ---- Admin Endpoints ----

    @app.get("/api/admin/stats")
    async def api_admin_stats(user: AuthenticatedUser = Depends(current_user)):
        if not require_admin_or_demo(user):
            return JSONResponse(status_code=403, content={"error": "Admin access required."})
        return await database.get_admin_stats()

    @app.get("/api/admin/withdrawals")
    async def api_admin_withdrawals(user: AuthenticatedUser = Depends(current_user)):
        if not require_admin_or_demo(user):
            return JSONResponse(status_code=403, content={"error": "Admin access required."})
        return {"items": await database.list_pending_withdrawals()}

    @app.post("/api/admin/withdrawals/{withdrawal_id}/status")
    async def api_admin_withdrawal_status(
        withdrawal_id: int,
        payload: AdminWithdrawalStatusRequest,
        user: AuthenticatedUser = Depends(current_user),
    ):
        if not require_admin_or_demo(user):
            return JSONResponse(status_code=403, content={"error": "Admin access required."})
        return await database.process_withdrawal_atomic(withdrawal_id, payload.status)

    if WEB_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")

        @app.get("/")
        async def index():
            return FileResponse(WEB_DIR / "index.html")

    return app


app = create_app()
