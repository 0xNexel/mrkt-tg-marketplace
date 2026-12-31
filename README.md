# MRKT v2 — Real Telegram NFT Gifts Marketplace (FastAPI + SQLite WAL + TonAPI + aiogram 3)

Self-hosted, production-grade **MRKT-style Telegram Mini App** for trading real collectible Telegram NFT Gifts on **TON** — featuring a live dual-source **NFT parser** (`t.me/nft` + TON blockchain **TonAPI v2**), real **500×500 HD Telegram NFT artwork**, multi-rail top-ups (**TON Direct + live SVG QR**, **@CryptoBot** webhooks, **Telegram Stars XTR**), **Provably Fair** channel-gated **Giveaways**, atomic integer `nanoTON` ledger, **Cart Sweep**, escrowed **Offers**, **Auctions**, background settlement workers, and an **aiogram 3** companion bot.

## What's Real in v2

- **Dual-Source Live NFT Parser (`app/nft_parser.py`):**
  - **SSRF-safe `t.me/nft/<Slug>-<Number>` parser:** Extracts real Telegram artwork, exact `Model` / `Backdrop` / `Symbol` traits & rarity `%`, owner, issued/supply count, and SVG gradient stops. Strictly allowlists `https://t.me/nft/...` (zero redirects, 512 KB cap).
  - **TON Blockchain Sync (TonAPI v2):** Ships with the **10 official Telegram Gift smart contract addresses** (`Plush Pepes`, `Durov's Caps`, `Precious Peaches`, `Astral Shards`, `Loot Bags`, `Vintage Cigars`, `Ion Gems`, `Perfume Bottles`, `Eternal Roses`, `Toy Bears`) to fetch real `500×500` HD WebP previews (`cache.tonkeeper.com`) and on-chain ownership/prices.
  - **TON Wallet Scanner:** Inspects any `EQ...`/`UQ...` wallet via TonAPI and highlights verified Telegram Gift NFTs with `Tonviewer` / `t.me/nft` links.
  - **Live TON/USD Rate:** Cached 60s from public TonAPI in integer micro-USD (never falls back to fake `1.0`).
- **Multi-Rail Real Top-Ups (`app/payments.py`):**
  - **TON Direct + Live SVG QR Code (`segno`):** Preset amounts (`5/10/25/50 TON`), `ton://transfer/...` QR SVG, 1-click **Open in Tonkeeper**, required `MRKT-<tg_id>` memo, on-demand **Check Deposit** watcher.
  - **@CryptoBot (Crypto Pay API):** Invoice creation, pull-verify, and raw-body HMAC-SHA256 webhook (`/api/webhooks/cryptobot`, key = `SHA256(CRYPTOBOT_API_TOKEN)`). Testnet URL is hard-blocked in `APP_ENV=prod`.
  - **Telegram Stars (`XTR`):** Native Bot API `createInvoiceLink` + `aiogram 3` `pre_checkout_query` & `successful_payment` idempotent settlement into integer `nanoTON`.
  - **Unified Wallet History:** Deposits, CryptoBot/Stars invoices, and TON withdrawals in one chronological view.
- **Provably Fair Giveaways & Channel Gate:**
  - `SHA-256` commit-reveal (`draw_seed_hash` published at creation; secret `draw_seed` stays masked until drawn, then revealed for independent verification).
  - Real Telegram channel membership check via Bot API `getChatMember` (when `BOT_TOKEN` is set), optional `min_volume_nano` trading volume requirement, and `max_participants` cap.
- **Background Auto-Settlement Workers (`app/workers.py`):**
  - Automatically settles expired auctions, draws expired giveaways, refunds stale escrowed offers, and sends best-effort Telegram alerts.
- **Admin Queue (`bot/main.py` & API):**
  - `/admin_stats`, `/withdrawals`, `/approve_withdraw <id>`, `/reject_withdraw <id>` (atomic refund on reject), `/parse <t.me/nft/Link>`, `/api/admin/withdrawals`.
- **Security & Guardrails:**
  - Integer-only `nanoTON` ledger (`0 float`), SQLite `WAL` + `foreign_keys = ON` + `BEGIN IMMEDIATE` + `asyncio.Lock()`.
  - Telegram `initData` HMAC-SHA256 + Relayer raw-body HMAC-SHA256 (`±300s` replay window).
  - Strict CSP (`script-src 'self' https://telegram.org`, `style-src 'self'`, `img-src 'self' data: https://t.me https://*.telegram.org https://*.telesco.pe https://cache.tonkeeper.com`), **zero `innerHTML`**, **zero inline styles**, non-root Docker (`127.0.0.1:8080`).

## Quickstart (Local / Docker)

```bash
cp .env.example .env
docker compose up -d --build
```

Open `http://127.0.0.1:8080` — the catalog seeds 21 listings/auctions and 2 Provably Fair giveaways enriched with real **500×500 HD Telegram NFT artwork** and live **TON/USD** pricing. All accounts start at **`0.00 TON`** (demo balance and faucet are disabled by default); fund your balance via real **TON Direct** (`MERCHANT_TON_ADDRESS` + `MRKT-<tg_id>` memo), **@CryptoBot** (`CRYPTOBOT_API_TOKEN`), **Telegram Stars (`XTR`)** (`BOT_TOKEN`), or admin `/credit_ton`.

To run the companion Telegram bot (`BOT_TOKEN` required in `.env`):

```bash
docker compose --profile bot up -d --build
```

## Tests

```bash
python -m pytest -v
```

**32 passed in 5.40s** against real ephemeral SQLite WAL databases (zero DB mocking): 10x concurrent buy race, cart sweep rollback, offer escrow/refund, auction outbid refund, 5x concurrent CryptoBot webhook HMAC idempotency, Stars amount-mismatch fail-closed, SSRF allowlist & real `t.me/nft` HTML parsing, TonAPI item parsing, SVG QR generation, Provably Fair SHA-256 commit-reveal, channel gate, background settlement workers, admin withdrawal refund, real `0.00 TON` starting balance / faucet-disabled check, prod fail-fast guards, and frontend CSP/XSS/zero-emoji static hygiene.

## License

MIT — © 2026 Roman Sharstsiuk (`0xNexel`)
