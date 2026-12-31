from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
from pathlib import Path
from urllib.parse import urlencode

import httpx
import pytest

from app.auth import AuthError, validate_ton_address, verify_telegram_init_data
from app.config import Settings
from app.db import Database, NANO, compute_fee_split
from app.main import create_app


def _sign_init_data(bot_token: str, user_id: int, username: str = "tester", auth_date: int | None = None) -> str:
    payload = {
        "auth_date": str(int(time.time()) if auth_date is None else auth_date),
        "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
        "user": json.dumps({"id": user_id, "username": username, "first_name": username.title()}, separators=(",", ":")),
    }
    dcs = "\n".join(f"{k}={v}" for k, v in sorted(payload.items(), key=lambda kv: kv[0]))
    secret = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    payload["hash"] = hmac.new(secret, dcs.encode("utf-8"), hashlib.sha256).hexdigest()
    return urlencode(payload)


def _sign_relayer(raw: bytes, secret: str, ts: int | None = None) -> dict[str, str]:
    stamp = str(int(time.time()) if ts is None else ts)
    sig = hmac.new(secret.encode("utf-8"), f"{stamp}.".encode("ascii") + raw, hashlib.sha256).hexdigest()
    return {"X-Relayer-Timestamp": stamp, "X-Relayer-Signature": sig, "Content-Type": "application/json"}


def _make_settings(tmp_path: Path, demo_mode: bool = True, app_env: str = "dev") -> Settings:
    return Settings(
        app_env=app_env,
        demo_mode=demo_mode,
        bot_token="123456:TEST_BOT_TOKEN",
        relayer_hmac_secret="super-secret-relayer-hmac-key",
        database_path=str(tmp_path / "mrkt_test.db"),
        admin_ids=frozenset({900001}),
    )


def _run(coro):
    return asyncio.run(coro)


def test_prod_forbids_demo_mode():
    with pytest.raises(RuntimeError, match="DEMO_MODE=true"):
        Settings(app_env="prod", demo_mode=True, bot_token="t", relayer_hmac_secret="a" * 20).validate()


def test_prod_requires_bot_token_and_relayer_secret():
    with pytest.raises(RuntimeError, match="BOT_TOKEN"):
        Settings(app_env="prod", demo_mode=False, bot_token="", relayer_hmac_secret="a" * 20).validate()
    with pytest.raises(RuntimeError, match="RELAYER_HMAC_SECRET"):
        Settings(app_env="prod", demo_mode=False, bot_token="tok", relayer_hmac_secret="short").validate()


def test_fee_split_exact_integer_nanoton():
    seller, market, ref = compute_fee_split(10_000_000_000, fee_bps=500, ref_share_bps=2000, has_referrer=True)
    assert seller == 9_500_000_000
    assert ref == 100_000_000
    assert market == 400_000_000
    assert seller + market + ref == 10_000_000_000

    # Odd nanoTON never creates or destroys dust
    s2, m2, r2 = compute_fee_split(1_000_000_003, fee_bps=500, ref_share_bps=2000, has_referrer=True)
    assert s2 + m2 + r2 == 1_000_000_003


def test_ton_address_validation():
    assert validate_ton_address("UQ" + "A" * 46)
    assert validate_ton_address("EQ" + "B" * 46)
    assert validate_ton_address("0:" + "a" * 64)
    assert not validate_ton_address("not-a-ton-address")
    assert not validate_ton_address("TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t")


def test_init_data_verification_valid_tampered_expired():
    token = "999:SECRET"
    good = _sign_init_data(token, user_id=4242, username="alice")
    u = verify_telegram_init_data(good, token)
    assert u.tg_id == 4242 and u.username == "alice"

    tampered = good.replace("alice", "mallory")
    with pytest.raises(AuthError):
        verify_telegram_init_data(tampered, token)

    expired = _sign_init_data(token, user_id=4242, auth_date=int(time.time()) - 90_000)
    with pytest.raises(AuthError, match="expired"):
        verify_telegram_init_data(expired, token)


def test_demo_header_rejected_in_non_demo_mode(tmp_path: Path):
    async def scenario():
        cfg = _make_settings(tmp_path, demo_mode=False, app_env="prod")
        app = create_app(cfg)
        await app.state.db.connect(seed_demo=False)
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                r = await client.get("/api/me", headers={"X-Demo-User": "777001"})
                assert r.status_code == 401
                good = _sign_init_data(cfg.bot_token, 555001, "real_user")
                r2 = await client.get("/api/me", headers={"X-Telegram-Init-Data": good})
                assert r2.status_code == 200
                assert r2.json()["tg_id"] == 555001
                # Demo faucet disabled in prod
                r3 = await client.post("/api/wallet/demo-faucet", headers={"X-Telegram-Init-Data": good})
                assert r3.status_code == 403
        finally:
            await app.state.db.close()

    _run(scenario())


def test_health_ready_and_strict_csp_headers(tmp_path: Path):
    async def scenario():
        cfg = _make_settings(tmp_path)
        app = create_app(cfg)
        await app.state.db.connect(seed_demo=True)
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                h = await client.get("/healthz")
                assert h.status_code == 200 and h.json()["status"] == "ok"
                assert "script-src 'self' https://telegram.org" in h.headers["content-security-policy"]
                assert "unsafe-inline" not in h.headers["content-security-policy"]
                assert h.headers["x-content-type-options"] == "nosniff"
                r = await client.get("/readyz")
                assert r.status_code == 200 and r.json()["status"] == "ready"
                idx = await client.get("/")
                assert idx.status_code == 200 and "MRKT" in idx.text
        finally:
            await app.state.db.close()

    _run(scenario())


def test_concurrent_buy_race_allows_exactly_one_winner(tmp_path: Path):
    async def scenario():
        cfg = _make_settings(tmp_path)
        app = create_app(cfg)
        db: Database = app.state.db
        await db.connect(seed_demo=True)
        try:
            items = await db.list_market(kind="fixed", sort="price_asc")
            target = items[0]
            listing_id = target["listing_id"]
            price = target["price_nano"]

            # Fund 10 distinct buyers so balance isn't the reason they fail
            buyer_ids = [880001 + i for i in range(10)]
            for bid in buyer_ids:
                await db.credit_ton_deposit_atomic(f"seed_{bid}", bid, price + NANO)

            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                resps = await asyncio.gather(
                    *[
                        client.post("/api/buy", json={"listing_id": listing_id}, headers={"X-Demo-User": str(bid)})
                        for bid in buyer_ids
                    ]
                )
            codes = [r.status_code for r in resps]
            assert codes.count(200) == 1, f"Expected 1 winner, got {codes}"
            assert codes.count(409) == 9

            # Verify no negative balances and total debits == 1 purchase
            profiles = [await db.get_user_profile(bid) for bid in buyer_ids]
            assert all(p["balance_nano"] >= 0 for p in profiles)
            charged = [p for p in profiles if p["balance_nano"] == NANO]
            assert len(charged) == 1
        finally:
            await db.close()

    _run(scenario())


def test_cart_sweep_all_or_nothing_atomicity(tmp_path: Path):
    async def scenario():
        cfg = _make_settings(tmp_path)
        app = create_app(cfg)
        db: Database = app.state.db
        await db.connect(seed_demo=True)
        try:
            fixed = await db.list_market(kind="fixed", sort="price_asc")
            l1, l2 = fixed[0], fixed[1]
            buyer = 990001
            # Fund enough for l1 ONLY, not l1 + l2
            await db.credit_ton_deposit_atomic("sweep_fund_1", buyer, l1["price_nano"])

            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                r_fail = await client.post(
                    "/api/cart/sweep",
                    json={"listing_ids": [l1["listing_id"], l2["listing_id"]]},
                    headers={"X-Demo-User": str(buyer)},
                )
                assert r_fail.status_code == 409
                prof = await db.get_user_profile(buyer)
                assert prof["balance_nano"] == l1["price_nano"]
                assert len(prof["gifts"]) == 0

                # Top up enough for both -> sweep succeeds atomically
                await db.credit_ton_deposit_atomic("sweep_fund_2", buyer, l2["price_nano"])
                r_ok = await client.post(
                    "/api/cart/sweep",
                    json={"listing_ids": [l1["listing_id"], l2["listing_id"]]},
                    headers={"X-Demo-User": str(buyer)},
                )
                assert r_ok.status_code == 200
                assert r_ok.json()["count"] == 2
                prof2 = await db.get_user_profile(buyer)
                assert prof2["balance_nano"] == 0
                assert len(prof2["gifts"]) == 2
        finally:
            await db.close()

    _run(scenario())


def test_offer_escrow_accept_and_auto_refund_competing_offers(tmp_path: Path):
    async def scenario():
        cfg = _make_settings(tmp_path)
        app = create_app(cfg)
        db: Database = app.state.db
        await db.connect(seed_demo=True)
        try:
            owner = 777001
            b1, b2 = 910001, 910002
            owner_prof = await db.get_user_profile(owner)
            gift_id = owner_prof["gifts"][0]["id"]

            await db.credit_ton_deposit_atomic("off_1", b1, 10 * NANO)
            await db.credit_ton_deposit_atomic("off_2", b2, 10 * NANO)

            o1 = await db.create_offer_atomic(b1, gift_id, 6 * NANO)
            o2 = await db.create_offer_atomic(b2, gift_id, 8 * NANO)
            assert (await db.get_user_profile(b1))["frozen_nano"] == 6 * NANO
            assert (await db.get_user_profile(b2))["frozen_nano"] == 8 * NANO

            # Accept o2 -> settles from b2 frozen_nano, auto-refunds o1
            res = await db.accept_offer_atomic(owner, o2["offer_id"])
            assert res["refunded_offers"] == 1
            b1_after = await db.get_user_profile(b1)
            b2_after = await db.get_user_profile(b2)
            assert b1_after["balance_nano"] == 10 * NANO and b1_after["frozen_nano"] == 0
            assert b2_after["balance_nano"] == 2 * NANO and b2_after["frozen_nano"] == 0

            # Double cancel/decline on already refunded offer fails closed (409)
            from app.db import MarketError
            with pytest.raises(MarketError) as exc:
                await db.cancel_or_decline_offer_atomic(b1, o1["offer_id"])
            assert exc.value.status_code == 409
        finally:
            await db.close()

    _run(scenario())


def test_auction_bid_outbid_refund_and_finalize(tmp_path: Path):
    async def scenario():
        cfg = _make_settings(tmp_path)
        app = create_app(cfg)
        db: Database = app.state.db
        await db.connect(seed_demo=True)
        try:
            auctions = await db.list_market(kind="auction")
            auc = auctions[0]
            lid = auc["listing_id"]
            start = auc["price_nano"]
            step = auc["min_step_nano"]
            seller = auc["seller_tg_id"]
            b1, b2 = 920001, 920002

            await db.credit_ton_deposit_atomic("auc_1", b1, start + 10 * NANO)
            await db.credit_ton_deposit_atomic("auc_2", b2, start + 10 * NANO)

            # Underbid rejected
            from app.db import MarketError
            with pytest.raises(MarketError):
                await db.place_auction_bid_atomic(b1, lid, start - 1)

            await db.place_auction_bid_atomic(b1, lid, start)
            assert (await db.get_user_profile(b1))["frozen_nano"] == start

            # Outbid refunds b1 immediately and freezes b2
            await db.place_auction_bid_atomic(b2, lid, start + step)
            b1_after = await db.get_user_profile(b1)
            b2_after = await db.get_user_profile(b2)
            assert b1_after["frozen_nano"] == 0 and b1_after["balance_nano"] == start + 10 * NANO
            assert b2_after["frozen_nano"] == start + step

            # Early finalize by non-seller rejected
            with pytest.raises(MarketError):
                await db.finalize_auction_atomic(b1, lid, force_end=True)

            settled = await db.finalize_auction_atomic(seller, lid, force_end=True)
            assert settled["status"] == "sold" and settled["winner_tg_id"] == b2
            assert (await db.get_user_profile(b2))["frozen_nano"] == 0
        finally:
            await db.close()

    _run(scenario())


def test_giveaway_lifecycle_and_duplicate_entry(tmp_path: Path):
    async def scenario():
        cfg = _make_settings(tmp_path)
        app = create_app(cfg)
        db: Database = app.state.db
        await db.connect(seed_demo=True)
        try:
            creator = 777001
            entrant = 930001
            from app.auth import AuthenticatedUser
            await db.ensure_user(AuthenticatedUser(tg_id=entrant, username="lucky", first_name="Lucky"))
            owned = [g for g in (await db.get_user_profile(creator))["gifts"] if g["status"] == "owned"][0]
            gw = await db.create_giveaway_atomic(creator, owned["id"], "Test Drop", "@test", 12)
            j1 = await db.join_giveaway_atomic(entrant, gw["giveaway_id"])
            j2 = await db.join_giveaway_atomic(entrant, gw["giveaway_id"])
            assert j1["joined_now"] is True and j2["joined_now"] is False
            assert j2["entries_count"] == 1

            drawn = await db.draw_giveaway_atomic(creator, gw["giveaway_id"])
            assert drawn["status"] == "drawn" and drawn["winner_tg_id"] == entrant
            assert (await db.get_gift_detail(owned["id"]))["owner_tg_id"] == entrant
        finally:
            await db.close()

    _run(scenario())


def test_ton_deposit_concurrent_idempotency_and_withdraw_validation(tmp_path: Path):
    async def scenario():
        cfg = _make_settings(tmp_path)
        app = create_app(cfg)
        db: Database = app.state.db
        await db.connect(seed_demo=True)
        try:
            uid = 940001
            results = await asyncio.gather(
                *[db.credit_ton_deposit_atomic("tx_same_hash_001", uid, 5 * NANO, f"MRKT-{uid}") for _ in range(5)]
            )
            assert sum(1 for r in results if r["credited"]) == 1
            assert (await db.get_user_profile(uid))["balance_nano"] == 5 * NANO

            from app.db import MarketError
            with pytest.raises(MarketError):
                await db.request_ton_withdrawal_atomic(uid, "bad-addr", 2 * NANO)
            with pytest.raises(MarketError):
                await db.request_ton_withdrawal_atomic(uid, "UQ" + "A" * 46, 100_000)
            with pytest.raises(MarketError):
                await db.request_ton_withdrawal_atomic(uid, "UQ" + "A" * 46, 9 * NANO)

            wd = await db.request_ton_withdrawal_atomic(uid, "UQ" + "A" * 46, 2 * NANO)
            assert wd["status"] == "pending"
            assert (await db.get_user_profile(uid))["balance_nano"] == 3 * NANO
        finally:
            await db.close()

    _run(scenario())


def test_relayer_hmac_security_and_idempotency(tmp_path: Path):
    async def scenario():
        cfg = _make_settings(tmp_path)
        app = create_app(cfg)
        await app.state.db.connect(seed_demo=True)
        try:
            body = json.dumps({
                "external_id": "relayer_msg_777",
                "user_tg_id": 777001,
                "collection_slug": "plush-pepe",
                "gift_number": 99999,
                "model": "Matrix Frog",
                "backdrop": "Cyberpunk",
                "symbol": "Code",
            }).encode("utf-8")

            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                # Bad signature -> 401
                r_bad = await client.post(
                    "/api/internal/relayer/deposit",
                    content=body,
                    headers={"X-Relayer-Timestamp": str(int(time.time())), "X-Relayer-Signature": "0" * 64, "Content-Type": "application/json"},
                )
                assert r_bad.status_code == 401

                # Stale timestamp -> 401
                r_old = await client.post(
                    "/api/internal/relayer/deposit",
                    content=body,
                    headers=_sign_relayer(body, cfg.relayer_hmac_secret, ts=int(time.time()) - 999),
                )
                assert r_old.status_code == 401

                # Valid -> creates once, duplicate -> idempotent no-op
                hdrs = _sign_relayer(body, cfg.relayer_hmac_secret)
                r1 = await client.post("/api/internal/relayer/deposit", content=body, headers=hdrs)
                r2 = await client.post("/api/internal/relayer/deposit", content=body, headers=hdrs)
                assert r1.status_code == 200 and r1.json()["created"] is True
                assert r2.status_code == 200 and r2.json()["duplicate"] is True
        finally:
            await app.state.db.close()

    _run(scenario())


def test_list_cancel_and_gift_withdraw_lifecycle(tmp_path: Path):
    async def scenario():
        cfg = _make_settings(tmp_path)
        app = create_app(cfg)
        db: Database = app.state.db
        await db.connect(seed_demo=True)
        try:
            owner = 777001
            owned = [g for g in (await db.get_user_profile(owner))["gifts"] if g["status"] == "owned"][0]
            listed = await db.create_listing_atomic(owner, owned["id"], "fixed", 12 * NANO)
            assert (await db.get_gift_detail(owned["id"]))["status"] == "listed"
            await db.cancel_listing_atomic(owner, listed["listing_id"])
            assert (await db.get_gift_detail(owned["id"]))["status"] == "owned"
            wd = await db.request_gift_withdraw_atomic(owner, owned["id"])
            assert wd["status"] == "withdrawing"
            assert (await db.get_gift_detail(owned["id"]))["status"] == "withdrawing"
        finally:
            await db.close()

    _run(scenario())


def test_market_filters_collections_and_ton_memo_parser(tmp_path: Path):
    from app.ton_watcher import parse_memo_user_id
    assert parse_memo_user_id("MRKT-777001") == 777001
    assert parse_memo_user_id("deposit mrkt-4242 thanks") == 4242
    assert parse_memo_user_id("no memo here") is None

    async def scenario():
        cfg = _make_settings(tmp_path)
        app = create_app(cfg)
        await app.state.db.connect(seed_demo=True)
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                colls = await client.get("/api/collections")
                assert colls.status_code == 200 and len(colls.json()["items"]) == 10
                pepes = await client.get("/api/market?collection=plush-pepe&kind=fixed")
                assert pepes.status_code == 200 and len(pepes.json()["items"]) >= 2
                stats = await client.get("/api/admin/stats", headers={"X-Demo-User": "777001"})
                assert stats.status_code == 200 and stats.json()["active_listings"] >= 18
                bad_extra = await client.post("/api/buy", json={"listing_id": 1, "price_nano": 1}, headers={"X-Demo-User": "777001"})
                assert bad_extra.status_code == 422
        finally:
            await app.state.db.close()

    _run(scenario())


def test_self_buy_and_invalid_auction_duration_rejected(tmp_path: Path):
    async def scenario():
        cfg = _make_settings(tmp_path)
        app = create_app(cfg)
        db: Database = app.state.db
        await db.connect(seed_demo=True)
        try:
            owner = 777001
            owned = [g for g in (await db.get_user_profile(owner))["gifts"] if g["status"] == "owned"][0]
            from app.db import MarketError
            with pytest.raises(MarketError):
                await db.create_listing_atomic(owner, owned["id"], "auction", 5 * NANO, duration_hours=999)
            listed = await db.create_listing_atomic(owner, owned["id"], "fixed", 5 * NANO)
            with pytest.raises(MarketError) as exc:
                await db.buy_listing_atomic(owner, listed["listing_id"])
            assert exc.value.status_code == 400
        finally:
            await db.close()

    _run(scenario())


def test_frontend_has_no_innerhtml_or_inline_styles():
    import re
    web_dir = Path(__file__).resolve().parent.parent / "web"
    banned_symbols = ("◆", "⏱", "✓", "★", "↗", "≈", "🔥", "🚀", "💎", "🎁", "⭐", "×")
    for fname in ("index.html", "app.js", "artwork.js"):
        src = (web_dir / fname).read_text(encoding="utf-8")
        for sym in banned_symbols:
            assert sym not in src, f"{fname} must not contain emoji/dingbat symbol {sym!r}"
        if fname.endswith(".js"):
            code = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
            code = re.sub(r"//.*", "", code)
            assert "innerHTML" not in code, f"{fname} must not use innerHTML"
            assert "outerHTML" not in code, f"{fname} must not use outerHTML"
            assert "insertAdjacentHTML" not in code, f"{fname} must not use insertAdjacentHTML"
            assert not re.search(r"\bstyle\s*:", code), f"{fname} must not set inline style attributes under strict CSP"
            assert "setAttribute('style'" not in code and 'setAttribute("style"' not in code


# ---- v2 Real Parser, Payments, QR, Provably Fair, Workers & Admin Tests ----


def test_prod_forbids_cryptobot_testnet():
    with pytest.raises(RuntimeError, match="testnet"):
        Settings(
            app_env="prod",
            demo_mode=False,
            bot_token="tok",
            relayer_hmac_secret="a" * 24,
            cryptobot_api_url="https://testnet-pay.crypt.bot/api",
        ).validate()


def test_tme_nft_ref_ssrf_allowlist():
    from app.nft_parser import ParserError, parse_tme_nft_ref

    assert parse_tme_nft_ref("PlushPepe-1") == ("PlushPepe", 1)
    assert parse_tme_nft_ref("https://t.me/nft/DurovsCap-42") == ("DurovsCap", 42)
    assert parse_tme_nft_ref("t.me/nft/AstralShard-144") == ("AstralShard", 144)

    for bad in (
        "http://127.0.0.1/nft/PlushPepe-1",
        "https://evil.com/nft/PlushPepe-1",
        "https://t.me@evil.com/nft/PlushPepe-1",
        "https://t.me/nft/PlushPepe-1?redirect=http://169.254.169.254",
        "https://t.me/nft/PlushPepe-1#frag",
        "https://t.me/other/PlushPepe-1",
        "javascript:alert(1)",
    ):
        with pytest.raises(ParserError):
            parse_tme_nft_ref(bad)


def test_tme_nft_html_parser_real_recorded_markup():
    from app.nft_parser import parse_tme_nft_html

    sample_html = """
    <meta property="og:title" content="Plush Pepe #1">
    <meta property="og:image" content="https://cdn4.telesco.pe/file/abc123.jpg">
    <linearGradient><stop stop-color="#4d5254"/><stop stop-color="#313638"/></linearGradient>
    <table>
      <tr><th>Owner</th><td>Pavel Durov</td></tr>
      <tr><th>Model</th><td>Pumpkin <mark>3%</mark></td></tr>
      <tr><th>Backdrop</th><td>Onyx Black <mark>2%</mark></td></tr>
      <tr><th>Symbol</th><td>Illuminati <mark>0.5%</mark></td></tr>
      <tr><th>Quantity</th><td>2 825/2 861 issued</td></tr>
    </table>
    """
    nft = parse_tme_nft_html(sample_html, "PlushPepe", 1)
    assert nft.collection_slug == "plush-pepe"
    assert nft.title == "Plush Pepe #1"
    assert nft.owner_name == "Pavel Durov"
    assert nft.model == "Pumpkin" and nft.model_rarity_bps == 300
    assert nft.backdrop == "Onyx Black" and nft.backdrop_rarity_bps == 200
    assert nft.symbol == "Illuminati" and nft.symbol_rarity_bps == 50
    assert nft.issued == 2825 and nft.supply == 2861
    assert nft.backdrop_hex_a == "#4d5254" and nft.backdrop_hex_b == "#313638"
    assert nft.image_url.startswith("https://cdn4.telesco.pe/")

    # SSRF / untrusted image host is stripped
    evil_html = sample_html.replace("https://cdn4.telesco.pe/file/abc123.jpg", "http://169.254.169.254/latest/meta-data/")
    nft_evil = parse_tme_nft_html(evil_html, "PlushPepe", 1)
    assert nft_evil.image_url == ""


def test_tonapi_item_parser_and_wallet_scanner_validation():
    from app.nft_parser import parse_tonapi_nft_item

    raw_item = {
        "address": "0:fd74c7313e4286a1bdb15ee3bda5fda4eb4478a96463ddaa893416d814e422d7",
        "index": 1598,
        "owner": {"address": "0:ee986f73c93d5e2ac1fa875888966ba5653a9279f7c672405bdc0d39d1183c57"},
        "collection": {"name": "Plush Pepes"},
        "metadata": {
            "name": "Plush Pepe #1598",
            "attributes": [
                {"trait_type": "Model", "value": "Gummy Frog"},
                {"trait_type": "Backdrop", "value": "Black"},
                {"trait_type": "Symbol", "value": "Hedgehog"},
            ],
        },
        "previews": [
            {"resolution": "100x100", "url": "https://cache.tonkeeper.com/imgproxy/small.webp"},
            {"resolution": "500x500", "url": "https://cache.tonkeeper.com/imgproxy/hd500.webp"},
        ],
        "sale": {"price": {"token_name": "TON", "value": "25000000000"}},
    }
    parsed = parse_tonapi_nft_item(raw_item, "plush-pepe", "PlushPepe")
    assert parsed is not None
    assert parsed.gift_number == 1598
    assert parsed.model == "Gummy Frog"
    assert parsed.image_url == "https://cache.tonkeeper.com/imgproxy/hd500.webp"
    assert parsed.sale_price_nano == 25_000_000_000
    assert parsed.tme_url == "https://t.me/nft/PlushPepe-1598"


def test_cryptobot_webhook_hmac_and_5x_concurrent_idempotency(tmp_path: Path):
    def _sign_cb(raw: bytes, token: str) -> str:
        key = hashlib.sha256(token.encode("utf-8")).digest()
        return hmac.new(key, raw, hashlib.sha256).hexdigest()

    async def scenario():
        token = "123456:CRYPTOBOT_TEST_TOKEN"
        cfg = Settings(
            app_env="dev",
            demo_mode=True,
            bot_token="123:TOK",
            relayer_hmac_secret="r" * 24,
            cryptobot_api_token=token,
            database_path=str(tmp_path / "cb_test.db"),
            enable_live_sync=False,
        )
        app = create_app(cfg)
        db: Database = app.state.db
        await db.connect(seed_demo=True)
        try:
            uid = 777001
            before = (await db.get_user_profile(uid))["balance_nano"]
            await db.create_deposit_invoice_atomic(
                provider="cryptobot",
                external_id="998877",
                user_tg_id=uid,
                amount_nano=7 * NANO,
                pay_amount_text="7",
                pay_currency="TON",
                pay_url="https://t.me/CryptoBot?start=IV998877",
            )
            body = json.dumps({
                "update_type": "invoice_paid",
                "payload": {"invoice_id": 998877, "status": "paid", "amount": "7"},
            }).encode("utf-8")

            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                # Bad signature -> 401
                r_bad = await client.post(
                    "/api/webhooks/cryptobot",
                    content=body,
                    headers={"Crypto-Pay-Api-Signature": "deadbeef", "Content-Type": "application/json"},
                )
                assert r_bad.status_code == 401

                # 5x concurrent valid webhooks -> exactly 1 credit!
                sig = _sign_cb(body, token)
                hdrs = {"Crypto-Pay-Api-Signature": sig, "Content-Type": "application/json"}
                resps = await asyncio.gather(
                    *[client.post("/api/webhooks/cryptobot", content=body, headers=hdrs) for _ in range(5)]
                )
                assert all(r.status_code == 200 for r in resps)
                credited_flags = [r.json().get("credited") for r in resps]
                assert credited_flags.count(True) == 1
                assert (await db.get_user_profile(uid))["balance_nano"] == before + 7 * NANO
        finally:
            await db.close()

    _run(scenario())


def test_telegram_stars_invoice_idempotency_and_amount_mismatch(tmp_path: Path):
    async def scenario():
        cfg = _make_settings(tmp_path)
        app = create_app(cfg)
        db: Database = app.state.db
        await db.connect(seed_demo=True)
        try:
            uid = 777001
            before = (await db.get_user_profile(uid))["balance_nano"]
            await db.create_deposit_invoice_atomic(
                provider="stars",
                external_id="st_test_001",
                user_tg_id=uid,
                amount_nano=1 * NANO,
                pay_amount_text="100",
                pay_currency="XTR",
                pay_url="https://t.me/$mockinvoice",
            )
            # Mismatched expected amount fails closed without crediting
            bad = await db.settle_deposit_invoice_atomic("stars", "st_test_001", expected_amount_nano=5 * NANO)
            assert bad["credited"] is False and bad["amount_mismatch"] is True
            assert (await db.get_user_profile(uid))["balance_nano"] == before

            ok1 = await db.settle_deposit_invoice_atomic("stars", "st_test_001", expected_amount_nano=1 * NANO)
            ok2 = await db.settle_deposit_invoice_atomic("stars", "st_test_001", expected_amount_nano=1 * NANO)
            assert ok1["credited"] is True
            assert ok2["credited"] is False and ok2["duplicate"] is True
            assert (await db.get_user_profile(uid))["balance_nano"] == before + 1 * NANO
        finally:
            await db.close()

    _run(scenario())


def test_qr_code_svg_endpoint_and_ton_uri(tmp_path: Path):
    from app.payments import generate_ton_transfer_uri

    ton_uri, tk_url = generate_ton_transfer_uri("UQ" + "A" * 46, "MRKT-777001", 5 * NANO)
    assert ton_uri.startswith("ton://transfer/UQ") and "amount=5000000000" in ton_uri and "text=MRKT-777001" in ton_uri
    assert tk_url.startswith("https://app.tonkeeper.com/transfer/UQ")

    async def scenario():
        cfg = _make_settings(tmp_path)
        app = create_app(cfg)
        await app.state.db.connect(seed_demo=True)
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                r = await client.get("/api/wallet/deposit-qr?amount_nano=5000000000", headers={"X-Demo-User": "777001"})
                assert r.status_code == 200
                assert "image/svg+xml" in r.headers["content-type"]
                assert b"<svg" in r.content
                txs = await client.get("/api/wallet/transactions", headers={"X-Demo-User": "777001"})
                assert txs.status_code == 200 and isinstance(txs.json()["items"], list)
        finally:
            await app.state.db.close()

    _run(scenario())


def test_giveaway_provably_fair_commit_reveal_and_volume_gate(tmp_path: Path):
    async def scenario():
        cfg = _make_settings(tmp_path)
        app = create_app(cfg)
        db: Database = app.state.db
        await db.connect(seed_demo=True)
        try:
            from app.auth import AuthenticatedUser
            creator = 777001
            low_vol = 950001
            high_vol = 950002
            await db.ensure_user(AuthenticatedUser(tg_id=low_vol, username="rookie", first_name="Rookie"))
            await db.ensure_user(AuthenticatedUser(tg_id=high_vol, username="pro", first_name="Pro"))
            # Give high_vol user trading volume >= 20 TON
            async with db.write_tx() as conn:
                await conn.execute("UPDATE users SET volume_nano = ? WHERE tg_id = ?", (25 * NANO, high_vol))

            owned = [g for g in (await db.get_user_profile(creator))["gifts"] if g["status"] == "owned"][0]
            gw = await db.create_giveaway_atomic(
                creator,
                owned["id"],
                "VIP Fair Drop",
                "@vip_channel",
                12,
                min_volume_nano=20 * NANO,
                max_participants=2,
            )
            seed_hash = gw["draw_seed_hash"]
            assert len(seed_hash) == 64

            # Seed MUST stay masked before draw
            listed = await db.list_giveaways()
            mine = [x for x in listed if x["id"] == gw["giveaway_id"]][0]
            assert mine["draw_seed"] == ""

            # Low-volume user blocked
            from app.db import MarketError
            with pytest.raises(MarketError) as exc:
                await db.join_giveaway_atomic(low_vol, gw["giveaway_id"])
            assert exc.value.status_code == 403

            await db.join_giveaway_atomic(high_vol, gw["giveaway_id"])
            drawn = await db.draw_giveaway_atomic(creator, gw["giveaway_id"])
            assert drawn["status"] == "drawn"
            assert drawn["winner_tg_id"] == high_vol
            # Verify SHA-256 commit-reveal
            assert hashlib.sha256(drawn["draw_seed"].encode("ascii")).hexdigest() == seed_hash
            expected_idx = int.from_bytes(
                hashlib.sha256(f"{drawn['draw_seed']}:{gw['giveaway_id']}".encode("ascii")).digest()[:8], "big"
            ) % 1
            assert drawn["winner_index"] == expected_idx
        finally:
            await db.close()

    _run(scenario())


def test_giveaway_channel_gate_with_bot_token(tmp_path: Path, monkeypatch):
    import app.main as main_mod

    async def scenario():
        cfg = _make_settings(tmp_path, demo_mode=True, app_env="dev")
        app = create_app(cfg)
        db: Database = app.state.db
        await db.connect(seed_demo=True)
        try:
            creator = 777001
            owned = [g for g in (await db.get_user_profile(creator))["gifts"] if g["status"] == "owned"][0]
            gw = await db.create_giveaway_atomic(creator, owned["id"], "Sub Drop", "@my_real_channel", 12)

            async def fake_non_member(*_args, **_kwargs):
                return False

            monkeypatch.setattr(main_mod, "verify_telegram_channel_membership", fake_non_member)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                r_deny = await client.post(f"/api/giveaways/{gw['giveaway_id']}/join", headers={"X-Demo-User": "777002"})
                assert r_deny.status_code == 403

                async def fake_member(*_args, **_kwargs):
                    return True

                monkeypatch.setattr(main_mod, "verify_telegram_channel_membership", fake_member)
                r_ok = await client.post(f"/api/giveaways/{gw['giveaway_id']}/join", headers={"X-Demo-User": "777002"})
                assert r_ok.status_code == 200 and r_ok.json()["joined_now"] is True
        finally:
            await db.close()

    _run(scenario())


def test_background_workers_settle_auctions_giveaways_and_expire_offers(tmp_path: Path):
    async def scenario():
        cfg = _make_settings(tmp_path)
        app = create_app(cfg)
        db: Database = app.state.db
        await db.connect(seed_demo=True)
        try:
            # 1. Expired auction settles cleanly
            auc = (await db.list_market(kind="auction"))[0]
            bidder = 960001
            await db.credit_ton_deposit_atomic("wk_bid", bidder, auc["price_nano"] + 5 * NANO)
            await db.place_auction_bid_atomic(bidder, auc["listing_id"], auc["price_nano"])
            settled_auc = await db.settle_expired_auctions(now_ts=int(auc["ends_at"]) + 10)
            assert any(x["listing_id"] == auc["listing_id"] and x["winner_tg_id"] == bidder for x in settled_auc)

            # 2. Expired giveaway auto-draws cleanly
            gws = await db.list_giveaways()
            gw = gws[0]
            drawn = await db.draw_expired_giveaways(now_ts=int(gw["ends_at"]) + 10)
            assert any(x["giveaway_id"] == gw["id"] and x["status"] == "drawn" for x in drawn)

            # 3. Stale offer expires and unfreezes TON
            buyer = 960002
            owner = 777001
            await db.credit_ton_deposit_atomic("wk_off", buyer, 10 * NANO)
            owned = [g for g in (await db.get_user_profile(owner))["gifts"] if g["status"] == "owned"][0]
            off = await db.create_offer_atomic(buyer, owned["id"], 4 * NANO, ttl_hours=1)
            assert (await db.get_user_profile(buyer))["frozen_nano"] == 4 * NANO
            expired = await db.expire_stale_offers(now_ts=off["expires_at"] + 5)
            assert len(expired) == 1 and expired[0]["offer_id"] == off["offer_id"]
            prof = await db.get_user_profile(buyer)
            assert prof["frozen_nano"] == 0 and prof["balance_nano"] == 10 * NANO
        finally:
            await db.close()

    _run(scenario())


def test_admin_withdrawal_approve_and_reject_refund(tmp_path: Path):
    async def scenario():
        cfg = _make_settings(tmp_path)
        app = create_app(cfg)
        db: Database = app.state.db
        await db.connect(seed_demo=True)
        try:
            uid = 970001
            await db.credit_ton_deposit_atomic("wd_seed", uid, 10 * NANO)
            w1 = await db.request_ton_withdrawal_atomic(uid, "UQ" + "A" * 46, 3 * NANO)
            w2 = await db.request_ton_withdrawal_atomic(uid, "UQ" + "B" * 46, 2 * NANO)
            assert (await db.get_user_profile(uid))["balance_nano"] == 5 * NANO

            # Approve w1 -> sent (no refund)
            r1 = await db.process_withdrawal_atomic(w1["withdrawal_id"], "sent")
            assert r1["status"] == "sent" and r1["refunded"] is False
            assert (await db.get_user_profile(uid))["balance_nano"] == 5 * NANO

            # Reject w2 -> failed (refunds 2 TON)
            r2 = await db.process_withdrawal_atomic(w2["withdrawal_id"], "failed")
            assert r2["status"] == "failed" and r2["refunded"] is True
            assert (await db.get_user_profile(uid))["balance_nano"] == 7 * NANO

            # Double-process fails closed (409)
            from app.db import MarketError
            with pytest.raises(MarketError) as exc:
                await db.process_withdrawal_atomic(w2["withdrawal_id"], "failed")
            assert exc.value.status_code == 409
        finally:
            await db.close()

    _run(scenario())


def test_parser_import_denied_for_non_admin_in_prod(tmp_path: Path):
    async def scenario():
        cfg = _make_settings(tmp_path, demo_mode=False, app_env="prod")
        app = create_app(cfg)
        await app.state.db.connect(seed_demo=False)
        try:
            good_user = _sign_init_data(cfg.bot_token, 555999, "regular_user")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                r1 = await client.post(
                    "/api/parser/import-tme",
                    json={"url": "https://t.me/nft/PlushPepe-1"},
                    headers={"X-Telegram-Init-Data": good_user},
                )
                assert r1.status_code == 403
                r2 = await client.post(
                    "/api/parser/sync-collection",
                    json={"collection_slug": "plush-pepe", "limit": 2},
                    headers={"X-Telegram-Init-Data": good_user},
                )
                assert r2.status_code == 403
        finally:
            await app.state.db.close()

    _run(scenario())


def test_rate_cache_micro_usd_no_fake_fallback(tmp_path: Path):
    from app.nft_parser import RateCache

    async def scenario():
        cfg = Settings(
            app_env="dev",
            demo_mode=True,
            tonapi_url="http://127.0.0.1:1",
            database_path=str(tmp_path / "rc.db"),
            enable_live_sync=False,
        )
        rc = RateCache(ttl_sec=60)
        res = await rc.get_ton_usd(cfg)
        assert res["available"] is False and res["usd_micro_per_ton"] is None

    _run(scenario())


def test_real_zero_balance_and_demo_faucet_disabled_by_default(tmp_path: Path):
    async def scenario():
        cfg = _make_settings(tmp_path, demo_mode=True, app_env="dev")
        assert cfg.enable_demo_faucet is False
        app = create_app(cfg)
        db: Database = app.state.db
        await db.connect(seed_demo=True)
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                me = await client.get("/api/me", headers={"X-Demo-User": "777001"})
                assert me.status_code == 200
                assert me.json()["balance_nano"] == 0

                faucet = await client.post("/api/wallet/demo-faucet", headers={"X-Demo-User": "777001"})
                assert faucet.status_code == 403
        finally:
            await db.close()

    _run(scenario())
