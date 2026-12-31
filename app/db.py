from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

import aiosqlite

from app.auth import AuthenticatedUser, validate_ton_address

NANO = 1_000_000_000


class MarketError(Exception):
    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def compute_fee_split(
    gross_nano: int,
    fee_bps: int,
    ref_share_bps: int,
    has_referrer: bool,
) -> tuple[int, int, int]:
    """Integer-only nanoTON fee math (zero float). Returns (seller_net, market_net, ref_reward)."""
    if gross_nano <= 0:
        raise ValueError("gross_nano must be positive")
    total_fee = (gross_nano * fee_bps) // 10_000
    ref_reward = (total_fee * ref_share_bps) // 10_000 if has_referrer and total_fee > 0 else 0
    market_net = total_fee - ref_reward
    seller_net = gross_nano - total_fee
    return seller_net, market_net, ref_reward


def _now_ts() -> int:
    return int(time.time())


def _gen_ref_code(tg_id: int) -> str:
    return f"mrkt{tg_id}{secrets.token_hex(2)}"


SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;

CREATE TABLE IF NOT EXISTS users (
    tg_id INTEGER PRIMARY KEY,
    username TEXT NOT NULL DEFAULT '',
    first_name TEXT NOT NULL DEFAULT '',
    balance_nano INTEGER NOT NULL DEFAULT 0 CHECK (balance_nano >= 0),
    frozen_nano INTEGER NOT NULL DEFAULT 0 CHECK (frozen_nano >= 0),
    ref_code TEXT NOT NULL UNIQUE,
    referred_by INTEGER REFERENCES users(tg_id),
    ref_earned_nano INTEGER NOT NULL DEFAULT 0 CHECK (ref_earned_nano >= 0),
    trades_count INTEGER NOT NULL DEFAULT 0,
    volume_nano INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS collections (
    slug TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    icon_key TEXT NOT NULL,
    supply INTEGER NOT NULL,
    sort_order INTEGER NOT NULL DEFAULT 0,
    tme_slug TEXT NOT NULL DEFAULT '',
    contract_address TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS gifts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    collection_slug TEXT NOT NULL REFERENCES collections(slug),
    gift_number INTEGER NOT NULL,
    model TEXT NOT NULL,
    model_rarity_bps INTEGER NOT NULL,
    backdrop TEXT NOT NULL,
    backdrop_hex_a TEXT NOT NULL,
    backdrop_hex_b TEXT NOT NULL,
    backdrop_rarity_bps INTEGER NOT NULL,
    symbol TEXT NOT NULL,
    symbol_rarity_bps INTEGER NOT NULL,
    owner_tg_id INTEGER NOT NULL REFERENCES users(tg_id),
    status TEXT NOT NULL DEFAULT 'owned'
        CHECK (status IN ('owned', 'listed', 'auction', 'giveaway', 'withdrawing', 'withdrawn')),
    image_url TEXT NOT NULL DEFAULT '',
    tme_url TEXT NOT NULL DEFAULT '',
    nft_address TEXT NOT NULL DEFAULT '',
    onchain_owner TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'seed',
    created_at INTEGER NOT NULL,
    UNIQUE(collection_slug, gift_number)
);
CREATE INDEX IF NOT EXISTS idx_gifts_owner ON gifts(owner_tg_id);
CREATE INDEX IF NOT EXISTS idx_gifts_collection ON gifts(collection_slug);

CREATE TABLE IF NOT EXISTS listings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    gift_id INTEGER NOT NULL REFERENCES gifts(id),
    seller_tg_id INTEGER NOT NULL REFERENCES users(tg_id),
    kind TEXT NOT NULL CHECK (kind IN ('fixed', 'auction')),
    price_nano INTEGER NOT NULL CHECK (price_nano > 0),
    min_step_nano INTEGER NOT NULL DEFAULT 100000000,
    highest_bid_nano INTEGER NOT NULL DEFAULT 0,
    highest_bidder_tg_id INTEGER REFERENCES users(tg_id),
    ends_at INTEGER,
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'sold', 'cancelled', 'expired')),
    created_at INTEGER NOT NULL,
    sold_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_listings_status ON listings(status, kind);
CREATE INDEX IF NOT EXISTS idx_listings_gift ON listings(gift_id);

CREATE TABLE IF NOT EXISTS offers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    gift_id INTEGER NOT NULL REFERENCES gifts(id),
    buyer_tg_id INTEGER NOT NULL REFERENCES users(tg_id),
    amount_nano INTEGER NOT NULL CHECK (amount_nano > 0),
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'accepted', 'declined', 'cancelled', 'refunded')),
    expires_at INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    resolved_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_offers_gift_status ON offers(gift_id, status);
CREATE INDEX IF NOT EXISTS idx_offers_buyer ON offers(buyer_tg_id, status);

CREATE TABLE IF NOT EXISTS giveaways (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    gift_id INTEGER NOT NULL REFERENCES gifts(id),
    creator_tg_id INTEGER NOT NULL REFERENCES users(tg_id),
    title TEXT NOT NULL,
    channel_username TEXT NOT NULL DEFAULT '',
    ends_at INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'drawn', 'cancelled')),
    winner_tg_id INTEGER REFERENCES users(tg_id),
    min_volume_nano INTEGER NOT NULL DEFAULT 0,
    max_participants INTEGER NOT NULL DEFAULT 0,
    draw_seed_hash TEXT NOT NULL DEFAULT '',
    draw_seed TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_giveaways_status ON giveaways(status);

CREATE TABLE IF NOT EXISTS giveaway_entries (
    giveaway_id INTEGER NOT NULL REFERENCES giveaways(id),
    user_tg_id INTEGER NOT NULL REFERENCES users(tg_id),
    joined_at INTEGER NOT NULL,
    PRIMARY KEY (giveaway_id, user_tg_id)
);

CREATE TABLE IF NOT EXISTS ton_deposits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tx_hash TEXT NOT NULL UNIQUE,
    user_tg_id INTEGER NOT NULL REFERENCES users(tg_id),
    amount_nano INTEGER NOT NULL CHECK (amount_nano > 0),
    memo TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS deposit_invoices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    provider TEXT NOT NULL CHECK (provider IN ('ton', 'cryptobot', 'stars')),
    external_id TEXT NOT NULL,
    user_tg_id INTEGER NOT NULL REFERENCES users(tg_id),
    amount_nano INTEGER NOT NULL CHECK (amount_nano > 0),
    pay_amount_text TEXT NOT NULL DEFAULT '',
    pay_currency TEXT NOT NULL DEFAULT 'TON',
    pay_url TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'paid', 'expired', 'failed')),
    created_at INTEGER NOT NULL,
    paid_at INTEGER,
    UNIQUE(provider, external_id)
);
CREATE INDEX IF NOT EXISTS idx_deposit_invoices_user ON deposit_invoices(user_tg_id, created_at DESC);

CREATE TABLE IF NOT EXISTS ton_withdrawals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_tg_id INTEGER NOT NULL REFERENCES users(tg_id),
    to_address TEXT NOT NULL,
    amount_nano INTEGER NOT NULL CHECK (amount_nano > 0),
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'sent', 'failed')),
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS gift_transfers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    external_id TEXT NOT NULL UNIQUE,
    gift_id INTEGER NOT NULL REFERENCES gifts(id),
    user_tg_id INTEGER NOT NULL REFERENCES users(tg_id),
    direction TEXT NOT NULL CHECK (direction IN ('deposit', 'withdraw')),
    status TEXT NOT NULL,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS activity (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type TEXT NOT NULL,
    gift_id INTEGER REFERENCES gifts(id),
    collection_slug TEXT,
    actor_tg_id INTEGER REFERENCES users(tg_id),
    counterparty_tg_id INTEGER REFERENCES users(tg_id),
    amount_nano INTEGER NOT NULL DEFAULT 0,
    meta_json TEXT NOT NULL DEFAULT '{}',
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_activity_created ON activity(created_at DESC);
"""

SEED_COLLECTIONS = [
    ("plush-pepe", "Plush Pepe", "pepe", 2861, 1, "PlushPepe", "EQBG-g6ahkAUGWpefWbx-D_9sQ8oWbvy6puuq78U2c4NUDFS"),
    ("durovs-cap", "Durov's Cap", "cap", 4774, 2, "DurovsCap", "EQD9ikZq6xPgKjzmdBG0G0S80RvUJjbwgHrPZXDKc_wsE84w"),
    ("precious-peach", "Precious Peach", "peach", 3120, 3, "PreciousPeach", "EQA4i58iuS9DUYRtUZ97sZo5mnkbiYUBpWXQOe3dEUCcP1W8"),
    ("astral-shard", "Astral Shard", "shard", 6140, 4, "AstralShard", "EQDIReleOkTxCD4g_XEm8xj0LYNg6-zMsTGAAwCA-vEbkGBu"),
    ("loot-bag", "Loot Bag", "bag", 14200, 5, "LootBag", "EQCE80Aln8YfldnQLwWMvOfloLGgmPY0eGDJz9ufG3gRui3D"),
    ("vintage-cigar", "Vintage Cigar", "cigar", 26800, 6, "VintageCigar", "EQACcQpR2fmdeENWdE2YGQWHVxSTyA8Zq4_k7rk_IaxCRXNe"),
    ("ion-gem", "Ion Gem", "gem", 4600, 7, "IonGem", "EQDL7HMbca0FufrjHFcRoiLkEiOXkXoO_vH2gVUN8JNp4khK"),
    ("perfume-bottle", "Perfume Bottle", "perfume", 5000, 8, "PerfumeBottle", "EQDJsN9OJBhKGZoWZWtkEpzkCfIu16Z9UzTWbYjeLpuHdT5f"),
    ("eternal-rose", "Eternal Rose", "rose", 39400, 9, "EternalRose", "EQDumy3bnZYzV4bSWMSSZkmXqx50XuH5d9RlX_yEi2FNlivk"),
    ("toy-bear", "Toy Bear", "bear", 51200, 10, "ToyBear", "EQC1gud6QO8NdJjVrqr7qFBMO0oQsktkvzhmIRoMKo8vxiyL"),
]

COLLECTION_BY_SLUG: dict[str, tuple[str, str, str, int, int, str, str]] = {
    row[0]: row for row in SEED_COLLECTIONS
}

COLLECTION_BY_TME_SLUG: dict[str, tuple[str, str, str, int, int, str, str]] = {
    row[5].lower(): row for row in SEED_COLLECTIONS
}

def backdrop_hex_pair(backdrop_name: str) -> tuple[str, str, str, int]:
    low = (backdrop_name or "").lower()
    mapping = [
        (("onyx", "black", "obsidian", "midnight", "charcoal"), ("Onyx Black", "#2B3245", "#111520", 150)),
        (("cyber", "neon", "teal", "aqua", "turquoise", "mint"), ("Cyberpunk", "#5B21B6", "#0E7490", 200)),
        (("blue", "cobalt", "navy", "denim", "marine", "indig"), ("Midnight Blue", "#1D4ED8", "#0F172A", 250)),
        (("emerald", "green", "shamrock", "jade", "forest", "lime", "pine"), ("Emerald", "#059669", "#064E3B", 300)),
        (("crimson", "red", "ruby", "scarlet", "burgundy", "coral", "rose", "cherry"), ("Crimson", "#BE123C", "#3B0718", 220)),
        (("gold", "amber", "bronze", "yellow", "honey", "caramel", "copper", "orange"), ("Gold Dust", "#B45309", "#291A06", 180)),
        (("lavender", "purple", "violet", "plum", "grape", "lilac", "orchid", "amethyst"), ("Lavender", "#6D28D9", "#1E1B4B", 280)),
        (("sapphire", "sky", "ice", "cyan", "arctic", "azure"), ("Sapphire", "#0284C7", "#082F49", 240)),
    ]
    for keys, result in mapping:
        if any(k in low for k in keys):
            return result
    return SEED_BACKDROPS[abs(sum(ord(ch) for ch in low)) % len(SEED_BACKDROPS)]

def _hash_seed(seed_hex: str) -> str:
    return hashlib.sha256(seed_hex.encode("ascii")).hexdigest()

SEED_BACKDROPS = [
    ("Onyx Black", "#2B3245", "#111520", 150),
    ("Cyberpunk", "#5B21B6", "#0E7490", 200),
    ("Midnight Blue", "#1D4ED8", "#0F172A", 250),
    ("Emerald", "#059669", "#064E3B", 300),
    ("Crimson", "#BE123C", "#3B0718", 220),
    ("Gold Dust", "#B45309", "#291A06", 180),
    ("Lavender", "#6D28D9", "#1E1B4B", 280),
    ("Sapphire", "#0284C7", "#082F49", 240),
]

SEED_LISTINGS: list[tuple[str, int, str, int, int, str, int, str, int, int]] = [
    ("plush-pepe", 104, "Cozy Galaxy", 120, 0, "Star", 80, "listed", 24_500_000_000, 0),
    ("plush-pepe", 412, "Emerald Frog", 180, 3, "Crown", 110, "listed", 27_900_000_000, 0),
    ("plush-pepe", 88, "Crypto King", 90, 5, "Diamond", 60, "auction", 31_000_000_000, 1),
    ("durovs-cap", 77, "Night Ops", 150, 2, "Lightning", 130, "listed", 18_400_000_000, 0),
    ("durovs-cap", 519, "Neon Wave", 210, 1, "Plane", 140, "listed", 16_800_000_000, 0),
    ("durovs-cap", 201, "Arctic Frost", 160, 7, "Snowflake", 170, "auction", 19_200_000_000, 1),
    ("precious-peach", 315, "Golden Core", 140, 5, "Sparkle", 120, "listed", 9_900_000_000, 0),
    ("precious-peach", 904, "Ruby Glow", 240, 4, "Heart", 180, "listed", 8_750_000_000, 0),
    ("astral-shard", 144, "Void Prism", 110, 1, "Moon", 100, "listed", 12_400_000_000, 0),
    ("astral-shard", 720, "Ice Nova", 190, 7, "Star", 140, "listed", 11_200_000_000, 0),
    ("loot-bag", 1022, "Bull Run", 250, 3, "Coin", 200, "listed", 6_400_000_000, 0),
    ("loot-bag", 450, "Shadow Vault", 180, 0, "Lock", 150, "listed", 7_150_000_000, 0),
    ("vintage-cigar", 881, "Cuban Gold", 220, 5, "Flame", 190, "listed", 4_800_000_000, 0),
    ("vintage-cigar", 2309, "Velvet Smoke", 270, 4, "Crown", 130, "listed", 4_350_000_000, 0),
    ("ion-gem", 63, "Quantum Core", 95, 1, "Atom", 85, "auction", 14_000_000_000, 1),
    ("ion-gem", 491, "Plasma Blue", 160, 2, "Hex", 140, "listed", 11_800_000_000, 0),
    ("perfume-bottle", 218, "Nocturne", 190, 6, "Sparkle", 160, "listed", 5_900_000_000, 0),
    ("eternal-rose", 1440, "Scarlet Bloom", 240, 4, "Heart", 175, "listed", 3_400_000_000, 0),
    ("eternal-rose", 5502, "Midnight Petal", 210, 0, "Moon", 165, "listed", 3_150_000_000, 0),
    ("toy-bear", 3091, "Honey Plush", 310, 5, "Star", 220, "listed", 2_200_000_000, 0),
    ("toy-bear", 772, "Mint Buddy", 260, 3, "Clover", 210, "listed", 2_450_000_000, 0),
]


class Database:
    def __init__(self, path: str, fee_bps: int = 500, ref_share_bps: int = 2000, min_withdraw_nano: int = NANO) -> None:
        self.path = path
        self.fee_bps = fee_bps
        self.ref_share_bps = ref_share_bps
        self.min_withdraw_nano = min_withdraw_nano
        self._conn: aiosqlite.Connection | None = None
        self._write_lock = asyncio.Lock()

    async def connect(self, seed_demo: bool = True) -> None:
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.path, isolation_level=None)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.executescript(SCHEMA_SQL)
        await self._ensure_columns()
        await self._backfill_collection_metadata()
        if seed_demo:
            await self.seed_initial_data()

    async def _ensure_columns(self) -> None:
        conn = self._require_conn()
        migrations = [
            ("collections", "tme_slug", "TEXT NOT NULL DEFAULT ''"),
            ("collections", "contract_address", "TEXT NOT NULL DEFAULT ''"),
            ("gifts", "image_url", "TEXT NOT NULL DEFAULT ''"),
            ("gifts", "tme_url", "TEXT NOT NULL DEFAULT ''"),
            ("gifts", "nft_address", "TEXT NOT NULL DEFAULT ''"),
            ("gifts", "onchain_owner", "TEXT NOT NULL DEFAULT ''"),
            ("gifts", "source", "TEXT NOT NULL DEFAULT 'seed'"),
            ("offers", "expires_at", "INTEGER NOT NULL DEFAULT 0"),
            ("giveaways", "min_volume_nano", "INTEGER NOT NULL DEFAULT 0"),
            ("giveaways", "max_participants", "INTEGER NOT NULL DEFAULT 0"),
            ("giveaways", "draw_seed_hash", "TEXT NOT NULL DEFAULT ''"),
            ("giveaways", "draw_seed", "TEXT NOT NULL DEFAULT ''"),
        ]
        for table, col, ddl in migrations:
            cur = await conn.execute(f"PRAGMA table_info({table})")
            existing = {row[1] for row in await cur.fetchall()}
            if col not in existing:
                await conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")

    async def _backfill_collection_metadata(self) -> None:
        async with self.write_tx() as conn:
            for slug, _name, _icon, _supply, _order, tme_slug, contract in SEED_COLLECTIONS:
                await conn.execute(
                    "UPDATE collections SET tme_slug = ?, contract_address = ? WHERE slug = ? AND (tme_slug = '' OR contract_address = '')",
                    (tme_slug, contract, slug),
                )
            cur = await conn.execute("SELECT id, draw_seed_hash FROM giveaways WHERE draw_seed_hash = ''")
            for row in await cur.fetchall():
                seed = secrets.token_hex(32)
                await conn.execute(
                    "UPDATE giveaways SET draw_seed = ?, draw_seed_hash = ? WHERE id = ?",
                    (seed, _hash_seed(seed), row["id"]),
                )

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    async def ping(self) -> bool:
        if self._conn is None:
            return False
        cur = await self._conn.execute("SELECT 1")
        row = await cur.fetchone()
        return row is not None and row[0] == 1

    def _require_conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database is not connected.")
        return self._conn

    @asynccontextmanager
    async def write_tx(self) -> AsyncIterator[aiosqlite.Connection]:
        conn = self._require_conn()
        async with self._write_lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                await conn.execute("COMMIT")
            except Exception:
                await conn.execute("ROLLBACK")
                raise

    async def seed_initial_data(self) -> None:
        now = _now_ts()
        async with self.write_tx() as conn:
            cur = await conn.execute("SELECT COUNT(*) FROM collections")
            if (await cur.fetchone())[0] > 0:
                return

            await conn.executemany(
                "INSERT INTO collections (slug, name, icon_key, supply, sort_order, tme_slug, contract_address) VALUES (?, ?, ?, ?, ?, ?, ?)",
                SEED_COLLECTIONS,
            )

            # Seed realistic market participants + demo trader
            seed_users = [
                (100001, "pepe_vault", "PepeVault", 120_000_000_000, 0, "mrktvault1", None, 48, 640_000_000_000),
                (100002, "ton_collector", "TonCollector", 85_000_000_000, 0, "mrktcoll2", 100001, 29, 310_000_000_000),
                (100003, "alpha_flipper", "AlphaFlipper", 60_000_000_000, 0, "mrktflip3", None, 17, 195_000_000_000),
                (777001, "trader", "MRKT User", 0, 0, "mrktuser01", 100001, 0, 0),
                (777002, "gift_whale", "Whale", 250_000_000_000, 0, "mrktwhale2", None, 64, 920_000_000_000),
            ]
            for tg_id, uname, fname, bal, frozen, rcode, ref_by, trades, vol in seed_users:
                await conn.execute(
                    """INSERT INTO users (tg_id, username, first_name, balance_nano, frozen_nano, ref_code, referred_by, trades_count, volume_nano, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (tg_id, uname, fname, bal, frozen, rcode, ref_by, trades, vol, now - 86_400 * 14),
                )

            sellers = [100001, 100002, 100003]
            for idx, (slug, num, model, m_bps, bd_idx, symbol, s_bps, _kind, price_nano, is_auc) in enumerate(SEED_LISTINGS):
                seller = sellers[idx % len(sellers)]
                bd_name, hex_a, hex_b, bd_bps = SEED_BACKDROPS[bd_idx]
                g_status = "auction" if is_auc else "listed"
                cur = await conn.execute(
                    """INSERT INTO gifts (collection_slug, gift_number, model, model_rarity_bps, backdrop, backdrop_hex_a, backdrop_hex_b, backdrop_rarity_bps, symbol, symbol_rarity_bps, owner_tg_id, status, tme_url, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        slug,
                        num,
                        model,
                        m_bps,
                        bd_name,
                        hex_a,
                        hex_b,
                        bd_bps,
                        symbol,
                        s_bps,
                        seller,
                        g_status,
                        f"https://t.me/nft/{COLLECTION_BY_SLUG[slug][5]}-{num}",
                        now - 3600 * (idx + 2),
                    ),
                )
                gift_id = cur.lastrowid
                ends_at = (now + 3600 * (10 + idx)) if is_auc else None
                min_step = max(250_000_000, price_nano // 20)
                await conn.execute(
                    """INSERT INTO listings (gift_id, seller_tg_id, kind, price_nano, min_step_nano, highest_bid_nano, highest_bidder_tg_id, ends_at, status, created_at)
                       VALUES (?, ?, ?, ?, ?, 0, NULL, ?, 'active', ?)""",
                    (gift_id, seller, "auction" if is_auc else "fixed", price_nano, min_step, ends_at, now - 1800 * (idx + 1)),
                )
                await conn.execute(
                    """INSERT INTO activity (event_type, gift_id, collection_slug, actor_tg_id, amount_nano, meta_json, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        "auction_started" if is_auc else "listed",
                        gift_id,
                        slug,
                        seller,
                        price_nano,
                        json.dumps({"gift_number": num, "model": model}),
                        now - 1800 * (idx + 1),
                    ),
                )

            # Owned gifts for demo trader (so Profile / My Gifts is immediately interactive)
            demo_owned = [
                ("durovs-cap", 1337, "Stealth Black", 140, 0, "Lightning", 130),
                ("plush-pepe", 999, "Mint Frog", 210, 3, "Clover", 190),
                ("astral-shard", 404, "Nebula", 130, 6, "Moon", 100),
                ("toy-bear", 111, "Golden Cub", 180, 5, "Crown", 120),
            ]
            demo_gift_ids: list[int] = []
            for slug, num, model, m_bps, bd_idx, symbol, s_bps in demo_owned:
                bd_name, hex_a, hex_b, bd_bps = SEED_BACKDROPS[bd_idx]
                cur = await conn.execute(
                    """INSERT INTO gifts (collection_slug, gift_number, model, model_rarity_bps, backdrop, backdrop_hex_a, backdrop_hex_b, backdrop_rarity_bps, symbol, symbol_rarity_bps, owner_tg_id, status, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 777001, 'owned', ?)""",
                    (slug, num, model, m_bps, bd_name, hex_a, hex_b, bd_bps, symbol, s_bps, now - 7200),
                )
                demo_gift_ids.append(cur.lastrowid)

            # Seed an incoming offer on demo trader's Plush Pepe #999 (escrowed from whale)
            offer_amt = 21_500_000_000
            await conn.execute(
                "UPDATE users SET balance_nano = balance_nano - ?, frozen_nano = frozen_nano + ? WHERE tg_id = 777002",
                (offer_amt, offer_amt),
            )
            await conn.execute(
                "INSERT INTO offers (gift_id, buyer_tg_id, amount_nano, status, created_at) VALUES (?, 777002, ?, 'open', ?)",
                (demo_gift_ids[1], offer_amt, now - 900),
            )
            await conn.execute(
                """INSERT INTO activity (event_type, gift_id, collection_slug, actor_tg_id, counterparty_tg_id, amount_nano, meta_json, created_at)
                   VALUES ('offer_created', ?, 'plush-pepe', 777002, 777001, ?, ?, ?)""",
                (demo_gift_ids[1], offer_amt, json.dumps({"gift_number": 999, "model": "Mint Frog"}), now - 900),
            )

            # Seed 2 live giveaways
            gw_specs = [
                ("eternal-rose", 7777, "Crimson Love", 200, 4, "Heart", 140, 100001, "New Year Rose Drop", "@mrkt_drops", 3600 * 18),
                ("toy-bear", 2026, "Cyber Bear", 170, 1, "Star", 110, 100002, "Community Bear Giveaway", "@ton_gifts_hub", 3600 * 30),
            ]
            for slug, num, model, m_bps, bd_idx, symbol, s_bps, creator, title, chan, dur in gw_specs:
                bd_name, hex_a, hex_b, bd_bps = SEED_BACKDROPS[bd_idx]
                cur = await conn.execute(
                    """INSERT INTO gifts (collection_slug, gift_number, model, model_rarity_bps, backdrop, backdrop_hex_a, backdrop_hex_b, backdrop_rarity_bps, symbol, symbol_rarity_bps, owner_tg_id, status, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'giveaway', ?)""",
                    (slug, num, model, m_bps, bd_name, hex_a, hex_b, bd_bps, symbol, s_bps, creator, now - 3600),
                )
                gw_gift_id = cur.lastrowid
                cur = await conn.execute(
                    """INSERT INTO giveaways (gift_id, creator_tg_id, title, channel_username, ends_at, status, min_volume_nano, max_participants, draw_seed_hash, draw_seed, created_at)
                       VALUES (?, ?, ?, ?, ?, 'active', 0, 500, ?, ?, ?)""",
                    (gw_gift_id, creator, title, chan, now + dur, _hash_seed(gw_seed := secrets.token_hex(32)), gw_seed, now - 3000),
                )
                gw_id = cur.lastrowid
                for entrant in (100001, 100002, 100003, 777002):
                    if entrant != creator:
                        await conn.execute(
                            "INSERT OR IGNORE INTO giveaway_entries (giveaway_id, user_tg_id, joined_at) VALUES (?, ?, ?)",
                            (gw_id, entrant, now - 1500),
                        )

            # Seed sample historical sales so Activity looks alive immediately
            await conn.execute(
                """INSERT INTO activity (event_type, gift_id, collection_slug, actor_tg_id, counterparty_tg_id, amount_nano, meta_json, created_at)
                   VALUES ('sold', 1, 'plush-pepe', 777002, 100001, 25500000000, ?, ?)""",
                (json.dumps({"gift_number": 104, "model": "Cozy Galaxy"}), now - 600),
            )
            await conn.execute(
                """INSERT INTO activity (event_type, gift_id, collection_slug, actor_tg_id, counterparty_tg_id, amount_nano, meta_json, created_at)
                   VALUES ('sold', 4, 'durovs-cap', 100003, 100002, 17900000000, ?, ?)""",
                (json.dumps({"gift_number": 77, "model": "Night Ops"}), now - 1200),
            )

    async def ensure_user(self, user: AuthenticatedUser, ref_code: str | None = None) -> dict[str, Any]:
        now = _now_ts()
        async with self.write_tx() as conn:
            cur = await conn.execute("SELECT * FROM users WHERE tg_id = ?", (user.tg_id,))
            existing = await cur.fetchone()
            if existing is not None:
                if (user.username and user.username != existing["username"]) or (
                    user.first_name and user.first_name != existing["first_name"]
                ):
                    await conn.execute(
                        "UPDATE users SET username = ?, first_name = ? WHERE tg_id = ?",
                        (user.username or existing["username"], user.first_name or existing["first_name"], user.tg_id),
                    )
                    cur = await conn.execute("SELECT * FROM users WHERE tg_id = ?", (user.tg_id,))
                    existing = await cur.fetchone()
                return dict(existing)

            referred_by: int | None = None
            if ref_code:
                rc = await conn.execute("SELECT tg_id FROM users WHERE ref_code = ?", (ref_code.strip(),))
                ref_row = await rc.fetchone()
                if ref_row and ref_row["tg_id"] != user.tg_id:
                    referred_by = int(ref_row["tg_id"])

            await conn.execute(
                """INSERT INTO users (tg_id, username, first_name, balance_nano, frozen_nano, ref_code, referred_by, created_at)
                   VALUES (?, ?, ?, 0, 0, ?, ?, ?)""",
                (user.tg_id, user.username, user.first_name, _gen_ref_code(user.tg_id), referred_by, now),
            )
            cur = await conn.execute("SELECT * FROM users WHERE tg_id = ?", (user.tg_id,))
            return dict(await cur.fetchone())

    async def get_user_profile(self, tg_id: int) -> dict[str, Any]:
        conn = self._require_conn()
        cur = await conn.execute("SELECT * FROM users WHERE tg_id = ?", (tg_id,))
        row = await cur.fetchone()
        if not row:
            raise MarketError("User not found.", 404)
        user = dict(row)
        rc = await conn.execute("SELECT COUNT(*) FROM users WHERE referred_by = ?", (tg_id,))
        user["referrals_count"] = (await rc.fetchone())[0]
        gc = await conn.execute(
            """SELECT g.*, c.name AS collection_name, c.icon_key,
                      l.id AS active_listing_id, l.kind AS active_listing_kind,
                      l.price_nano AS active_listing_price_nano, l.highest_bid_nano AS active_highest_bid_nano
               FROM gifts g
               JOIN collections c ON c.slug = g.collection_slug
               LEFT JOIN listings l ON l.gift_id = g.id AND l.status = 'active'
               WHERE g.owner_tg_id = ?
               ORDER BY g.id DESC""",
            (tg_id,),
        )
        user["gifts"] = [dict(r) for r in await gc.fetchall()]
        wc = await conn.execute(
            "SELECT * FROM ton_withdrawals WHERE user_tg_id = ? ORDER BY created_at DESC LIMIT 10",
            (tg_id,),
        )
        user["withdrawals"] = [dict(r) for r in await wc.fetchall()]
        return user

    async def list_collections(self) -> list[dict[str, Any]]:
        conn = self._require_conn()
        cur = await conn.execute(
            """SELECT c.*,
                      COUNT(l.id) AS listed_count,
                      COALESCE(MIN(CASE WHEN l.kind = 'auction' AND l.highest_bid_nano > l.price_nano THEN l.highest_bid_nano ELSE l.price_nano END), 0) AS floor_nano,
                      COALESCE((SELECT SUM(a.amount_nano) FROM activity a WHERE a.collection_slug = c.slug AND a.event_type IN ('sold','offer_accepted','auction_settled') AND a.created_at >= ?), 0) AS volume_24h_nano,
                      COALESCE((SELECT g2.image_url FROM gifts g2 WHERE g2.collection_slug = c.slug AND g2.image_url != '' ORDER BY g2.id ASC LIMIT 1), '') AS preview_image_url
               FROM collections c
               LEFT JOIN gifts g ON g.collection_slug = c.slug
               LEFT JOIN listings l ON l.gift_id = g.id AND l.status = 'active'
               GROUP BY c.slug
               ORDER BY c.sort_order ASC""",
            (_now_ts() - 86_400,),
        )
        return [dict(r) for r in await cur.fetchall()]

    async def list_market(
        self,
        collection: str | None = None,
        kind: str | None = None,
        backdrop: str | None = None,
        search: str | None = None,
        sort: str = "price_asc",
    ) -> list[dict[str, Any]]:
        conn = self._require_conn()
        clauses = ["l.status = 'active'"]
        params: list[Any] = []
        if collection and collection != "all":
            clauses.append("g.collection_slug = ?")
            params.append(collection)
        if kind in {"fixed", "auction"}:
            clauses.append("l.kind = ?")
            params.append(kind)
        if backdrop and backdrop != "all":
            clauses.append("g.backdrop = ?")
            params.append(backdrop)
        if search and search.strip():
            term = f"%{search.strip()}%"
            clauses.append("(c.name LIKE ? OR g.model LIKE ? OR g.backdrop LIKE ? OR g.symbol LIKE ? OR CAST(g.gift_number AS TEXT) LIKE ?)")
            params.extend([term, term, term, term, term])

        order_map = {
            "price_asc": "effective_price ASC, l.id DESC",
            "price_desc": "effective_price DESC, l.id DESC",
            "newest": "l.created_at DESC, l.id DESC",
            "rarity": "g.model_rarity_bps ASC, l.id DESC",
            "number": "g.gift_number ASC, l.id DESC",
        }
        order_sql = order_map.get(sort, order_map["price_asc"])
        where_sql = " AND ".join(clauses)
        cur = await conn.execute(
            f"""SELECT l.id AS listing_id, l.kind, l.price_nano, l.min_step_nano,
                       l.highest_bid_nano, l.highest_bidder_tg_id, l.ends_at, l.seller_tg_id, l.created_at AS listed_at,
                       CASE WHEN l.kind = 'auction' AND l.highest_bid_nano > l.price_nano THEN l.highest_bid_nano ELSE l.price_nano END AS effective_price,
                       g.id AS gift_id, g.collection_slug, g.gift_number, g.model, g.model_rarity_bps,
                       g.backdrop, g.backdrop_hex_a, g.backdrop_hex_b, g.backdrop_rarity_bps,
                       g.symbol, g.symbol_rarity_bps, g.owner_tg_id, g.status AS gift_status,
                       g.image_url, g.tme_url, g.nft_address, g.onchain_owner, g.source,
                       c.name AS collection_name, c.icon_key, c.tme_slug, c.contract_address,
                       u.username AS seller_username, u.first_name AS seller_name,
                       (SELECT COUNT(*) FROM offers o WHERE o.gift_id = g.id AND o.status = 'open') AS open_offers_count
                FROM listings l
                JOIN gifts g ON g.id = l.gift_id
                JOIN collections c ON c.slug = g.collection_slug
                JOIN users u ON u.tg_id = l.seller_tg_id
                WHERE {where_sql}
                ORDER BY {order_sql}
                LIMIT 100""",
            params,
        )
        return [dict(r) for r in await cur.fetchall()]

    async def get_gift_detail(self, gift_id: int) -> dict[str, Any]:
        conn = self._require_conn()
        cur = await conn.execute(
            """SELECT g.*, c.name AS collection_name, c.icon_key, c.supply, c.tme_slug, c.contract_address,
                      u.username AS owner_username, u.first_name AS owner_name,
                      l.id AS listing_id, l.kind AS listing_kind, l.price_nano AS listing_price_nano,
                      l.min_step_nano, l.highest_bid_nano, l.highest_bidder_tg_id, l.ends_at AS listing_ends_at,
                      l.seller_tg_id
               FROM gifts g
               JOIN collections c ON c.slug = g.collection_slug
               JOIN users u ON u.tg_id = g.owner_tg_id
               LEFT JOIN listings l ON l.gift_id = g.id AND l.status = 'active'
               WHERE g.id = ?""",
            (gift_id,),
        )
        row = await cur.fetchone()
        if not row:
            raise MarketError("Gift not found.", 404)
        gift = dict(row)
        fc = await conn.execute(
            """SELECT COALESCE(MIN(price_nano), 0) FROM listings l
               JOIN gifts g ON g.id = l.gift_id
               WHERE g.collection_slug = ? AND l.status = 'active'""",
            (gift["collection_slug"],),
        )
        gift["collection_floor_nano"] = (await fc.fetchone())[0]
        oc = await conn.execute(
            """SELECT o.*, u.username AS buyer_username, u.first_name AS buyer_name
               FROM offers o JOIN users u ON u.tg_id = o.buyer_tg_id
               WHERE o.gift_id = ? AND o.status = 'open'
               ORDER BY o.amount_nano DESC""",
            (gift_id,),
        )
        gift["offers"] = [dict(r) for r in await oc.fetchall()]
        ac = await conn.execute(
            """SELECT a.*, u.username AS actor_username, u.first_name AS actor_name
               FROM activity a LEFT JOIN users u ON u.tg_id = a.actor_tg_id
               WHERE a.gift_id = ?
               ORDER BY a.created_at DESC LIMIT 12""",
            (gift_id,),
        )
        gift["history"] = [dict(r) for r in await ac.fetchall()]
        return gift

    async def _refund_other_open_offers_in_tx(
        self,
        conn: aiosqlite.Connection,
        gift_id: int,
        exclude_offer_id: int | None,
        now: int,
    ) -> int:
        if exclude_offer_id is None:
            cur = await conn.execute(
                "SELECT id, buyer_tg_id, amount_nano FROM offers WHERE gift_id = ? AND status = 'open'",
                (gift_id,),
            )
        else:
            cur = await conn.execute(
                "SELECT id, buyer_tg_id, amount_nano FROM offers WHERE gift_id = ? AND status = 'open' AND id != ?",
                (gift_id, exclude_offer_id),
            )
        rows = await cur.fetchall()
        refunded = 0
        for row in rows:
            upd = await conn.execute(
                "UPDATE offers SET status = 'refunded', resolved_at = ? WHERE id = ? AND status = 'open'",
                (now, row["id"]),
            )
            if upd.rowcount == 1:
                await conn.execute(
                    "UPDATE users SET frozen_nano = frozen_nano - ?, balance_nano = balance_nano + ? WHERE tg_id = ? AND frozen_nano >= ?",
                    (row["amount_nano"], row["amount_nano"], row["buyer_tg_id"], row["amount_nano"]),
                )
                refunded += 1
        return refunded

    async def _settle_trade_in_tx(
        self,
        conn: aiosqlite.Connection,
        seller_tg_id: int,
        buyer_tg_id: int,
        gross_nano: int,
        gift_id: int,
        collection_slug: str,
        event_type: str,
        meta: dict[str, Any],
        now: int,
        debit_from_frozen: bool = False,
    ) -> dict[str, int]:
        if debit_from_frozen:
            deb = await conn.execute(
                "UPDATE users SET frozen_nano = frozen_nano - ?, trades_count = trades_count + 1, volume_nano = volume_nano + ? WHERE tg_id = ? AND frozen_nano >= ?",
                (gross_nano, gross_nano, buyer_tg_id, gross_nano),
            )
        else:
            deb = await conn.execute(
                "UPDATE users SET balance_nano = balance_nano - ?, trades_count = trades_count + 1, volume_nano = volume_nano + ? WHERE tg_id = ? AND balance_nano >= ?",
                (gross_nano, gross_nano, buyer_tg_id, gross_nano),
            )
        if deb.rowcount != 1:
            raise MarketError("Insufficient TON balance.", 409)

        rc = await conn.execute("SELECT referred_by FROM users WHERE tg_id = ?", (seller_tg_id,))
        ref_row = await rc.fetchone()
        referrer_id = int(ref_row["referred_by"]) if ref_row and ref_row["referred_by"] else None
        seller_net, market_net, ref_reward = compute_fee_split(
            gross_nano=gross_nano,
            fee_bps=self.fee_bps,
            ref_share_bps=self.ref_share_bps,
            has_referrer=referrer_id is not None and referrer_id != seller_tg_id,
        )

        await conn.execute(
            "UPDATE users SET balance_nano = balance_nano + ?, trades_count = trades_count + 1, volume_nano = volume_nano + ? WHERE tg_id = ?",
            (seller_net, gross_nano, seller_tg_id),
        )
        if referrer_id and ref_reward > 0 and referrer_id != seller_tg_id:
            await conn.execute(
                "UPDATE users SET balance_nano = balance_nano + ?, ref_earned_nano = ref_earned_nano + ? WHERE tg_id = ?",
                (ref_reward, ref_reward, referrer_id),
            )

        await conn.execute(
            "UPDATE gifts SET owner_tg_id = ?, status = 'owned' WHERE id = ?",
            (buyer_tg_id, gift_id),
        )
        await conn.execute(
            """INSERT INTO activity (event_type, gift_id, collection_slug, actor_tg_id, counterparty_tg_id, amount_nano, meta_json, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (event_type, gift_id, collection_slug, buyer_tg_id, seller_tg_id, gross_nano, json.dumps(meta), now),
        )
        return {
            "gross_nano": gross_nano,
            "seller_net_nano": seller_net,
            "market_net_nano": market_net,
            "ref_reward_nano": ref_reward,
        }

    async def buy_listing_atomic(self, buyer_tg_id: int, listing_id: int) -> dict[str, Any]:
        now = _now_ts()
        async with self.write_tx() as conn:
            cur = await conn.execute(
                """SELECT l.*, g.collection_slug, g.gift_number, g.model
                   FROM listings l JOIN gifts g ON g.id = l.gift_id
                   WHERE l.id = ?""",
                (listing_id,),
            )
            listing = await cur.fetchone()
            if not listing:
                raise MarketError("Listing not found.", 404)
            if listing["status"] != "active" or listing["kind"] != "fixed":
                raise MarketError("Listing is no longer available for instant buy.", 409)
            if listing["seller_tg_id"] == buyer_tg_id:
                raise MarketError("You cannot buy your own listing.", 400)

            upd = await conn.execute(
                "UPDATE listings SET status = 'sold', sold_at = ? WHERE id = ? AND status = 'active' AND kind = 'fixed'",
                (now, listing_id),
            )
            if upd.rowcount != 1:
                raise MarketError("Listing was just purchased by someone else.", 409)

            payout = await self._settle_trade_in_tx(
                conn=conn,
                seller_tg_id=listing["seller_tg_id"],
                buyer_tg_id=buyer_tg_id,
                gross_nano=listing["price_nano"],
                gift_id=listing["gift_id"],
                collection_slug=listing["collection_slug"],
                event_type="sold",
                meta={"gift_number": listing["gift_number"], "model": listing["model"]},
                now=now,
            )
            refunded = await self._refund_other_open_offers_in_tx(conn, listing["gift_id"], None, now)
            return {
                "listing_id": listing_id,
                "gift_id": listing["gift_id"],
                "refunded_offers": refunded,
                **payout,
            }

    async def sweep_cart_atomic(self, buyer_tg_id: int, listing_ids: list[int]) -> dict[str, Any]:
        unique_ids = list(dict.fromkeys(listing_ids))
        if not unique_ids:
            raise MarketError("Cart is empty.", 400)
        if len(unique_ids) > 25:
            raise MarketError("Maximum 25 gifts per sweep.", 400)
        now = _now_ts()
        async with self.write_tx() as conn:
            total_nano = 0
            purchased: list[dict[str, Any]] = []
            for lid in unique_ids:
                cur = await conn.execute(
                    """SELECT l.*, g.collection_slug, g.gift_number, g.model
                       FROM listings l JOIN gifts g ON g.id = l.gift_id
                       WHERE l.id = ?""",
                    (lid,),
                )
                listing = await cur.fetchone()
                if not listing or listing["status"] != "active" or listing["kind"] != "fixed":
                    raise MarketError(f"Listing #{lid} is no longer available — cart sweep cancelled.", 409)
                if listing["seller_tg_id"] == buyer_tg_id:
                    raise MarketError(f"Cannot sweep your own listing #{lid}.", 400)
                total_nano += int(listing["price_nano"])
                upd = await conn.execute(
                    "UPDATE listings SET status = 'sold', sold_at = ? WHERE id = ? AND status = 'active' AND kind = 'fixed'",
                    (now, lid),
                )
                if upd.rowcount != 1:
                    raise MarketError(f"Listing #{lid} was already sold — cart sweep rolled back.", 409)
                payout = await self._settle_trade_in_tx(
                    conn=conn,
                    seller_tg_id=listing["seller_tg_id"],
                    buyer_tg_id=buyer_tg_id,
                    gross_nano=listing["price_nano"],
                    gift_id=listing["gift_id"],
                    collection_slug=listing["collection_slug"],
                    event_type="sold",
                    meta={"gift_number": listing["gift_number"], "model": listing["model"], "sweep": True},
                    now=now,
                )
                await self._refund_other_open_offers_in_tx(conn, listing["gift_id"], None, now)
                purchased.append({"listing_id": lid, "gift_id": listing["gift_id"], **payout})
            return {"count": len(purchased), "total_nano": total_nano, "items": purchased}

    async def create_listing_atomic(
        self,
        seller_tg_id: int,
        gift_id: int,
        kind: str,
        price_nano: int,
        duration_hours: int = 24,
    ) -> dict[str, Any]:
        if kind not in {"fixed", "auction"}:
            raise MarketError("Invalid listing kind.", 400)
        if price_nano < 100_000_000:
            raise MarketError("Minimum listing price is 0.10 TON.", 400)
        if kind == "auction" and not (1 <= duration_hours <= 168):
            raise MarketError("Auction duration must be 1–168 hours.", 400)
        now = _now_ts()
        async with self.write_tx() as conn:
            cur = await conn.execute("SELECT * FROM gifts WHERE id = ?", (gift_id,))
            gift = await cur.fetchone()
            if not gift:
                raise MarketError("Gift not found.", 404)
            if gift["owner_tg_id"] != seller_tg_id:
                raise MarketError("You do not own this gift.", 403)
            if gift["status"] != "owned":
                raise MarketError(f"Gift is currently {gift['status']} and cannot be listed.", 409)

            new_gstatus = "auction" if kind == "auction" else "listed"
            upd = await conn.execute(
                "UPDATE gifts SET status = ? WHERE id = ? AND owner_tg_id = ? AND status = 'owned'",
                (new_gstatus, gift_id, seller_tg_id),
            )
            if upd.rowcount != 1:
                raise MarketError("Gift state changed concurrently.", 409)

            ends_at = now + duration_hours * 3600 if kind == "auction" else None
            min_step = max(100_000_000, price_nano // 20)
            ins = await conn.execute(
                """INSERT INTO listings (gift_id, seller_tg_id, kind, price_nano, min_step_nano, ends_at, status, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, 'active', ?)""",
                (gift_id, seller_tg_id, kind, price_nano, min_step, ends_at, now),
            )
            listing_id = ins.lastrowid
            await conn.execute(
                """INSERT INTO activity (event_type, gift_id, collection_slug, actor_tg_id, amount_nano, meta_json, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    "auction_started" if kind == "auction" else "listed",
                    gift_id,
                    gift["collection_slug"],
                    seller_tg_id,
                    price_nano,
                    json.dumps({"gift_number": gift["gift_number"], "model": gift["model"]}),
                    now,
                ),
            )
            return {"listing_id": listing_id, "gift_id": gift_id, "kind": kind, "price_nano": price_nano, "ends_at": ends_at}

    async def cancel_listing_atomic(self, seller_tg_id: int, listing_id: int) -> dict[str, Any]:
        now = _now_ts()
        async with self.write_tx() as conn:
            cur = await conn.execute("SELECT * FROM listings WHERE id = ?", (listing_id,))
            listing = await cur.fetchone()
            if not listing:
                raise MarketError("Listing not found.", 404)
            if listing["seller_tg_id"] != seller_tg_id:
                raise MarketError("Not your listing.", 403)
            if listing["status"] != "active":
                raise MarketError("Listing is not active.", 409)
            if listing["kind"] == "auction" and listing["highest_bid_nano"] > 0:
                raise MarketError("Cannot cancel an auction that already has bids.", 409)

            upd = await conn.execute(
                "UPDATE listings SET status = 'cancelled' WHERE id = ? AND status = 'active'",
                (listing_id,),
            )
            if upd.rowcount != 1:
                raise MarketError("Listing already resolved.", 409)
            await conn.execute("UPDATE gifts SET status = 'owned' WHERE id = ?", (listing["gift_id"],))
            gc = await conn.execute("SELECT collection_slug, gift_number, model FROM gifts WHERE id = ?", (listing["gift_id"],))
            g = await gc.fetchone()
            await conn.execute(
                """INSERT INTO activity (event_type, gift_id, collection_slug, actor_tg_id, amount_nano, meta_json, created_at)
                   VALUES ('delisted', ?, ?, ?, ?, ?, ?)""",
                (listing["gift_id"], g["collection_slug"], seller_tg_id, listing["price_nano"], json.dumps({"gift_number": g["gift_number"], "model": g["model"]}), now),
            )
            return {"listing_id": listing_id, "status": "cancelled"}

    async def create_offer_atomic(self, buyer_tg_id: int, gift_id: int, amount_nano: int, ttl_hours: int = 72) -> dict[str, Any]:
        if amount_nano < 100_000_000:
            raise MarketError("Minimum offer is 0.10 TON.", 400)
        now = _now_ts()
        expires_at = now + max(1, ttl_hours) * 3600
        async with self.write_tx() as conn:
            gc = await conn.execute("SELECT * FROM gifts WHERE id = ?", (gift_id,))
            gift = await gc.fetchone()
            if not gift:
                raise MarketError("Gift not found.", 404)
            if gift["owner_tg_id"] == buyer_tg_id:
                raise MarketError("Cannot make an offer on your own gift.", 400)
            if gift["status"] in {"giveaway", "withdrawing", "withdrawn"}:
                raise MarketError("Offers are disabled for this gift state.", 409)

            deb = await conn.execute(
                "UPDATE users SET balance_nano = balance_nano - ?, frozen_nano = frozen_nano + ? WHERE tg_id = ? AND balance_nano >= ?",
                (amount_nano, amount_nano, buyer_tg_id, amount_nano),
            )
            if deb.rowcount != 1:
                raise MarketError("Insufficient available TON balance for offer escrow.", 409)

            ins = await conn.execute(
                "INSERT INTO offers (gift_id, buyer_tg_id, amount_nano, status, expires_at, created_at) VALUES (?, ?, ?, 'open', ?, ?)",
                (gift_id, buyer_tg_id, amount_nano, expires_at, now),
            )
            await conn.execute(
                """INSERT INTO activity (event_type, gift_id, collection_slug, actor_tg_id, counterparty_tg_id, amount_nano, meta_json, created_at)
                   VALUES ('offer_created', ?, ?, ?, ?, ?, ?, ?)""",
                (gift_id, gift["collection_slug"], buyer_tg_id, gift["owner_tg_id"], amount_nano, json.dumps({"gift_number": gift["gift_number"], "model": gift["model"]}), now),
            )
            return {"offer_id": ins.lastrowid, "gift_id": gift_id, "amount_nano": amount_nano, "status": "open", "expires_at": expires_at}

    async def accept_offer_atomic(self, owner_tg_id: int, offer_id: int) -> dict[str, Any]:
        now = _now_ts()
        async with self.write_tx() as conn:
            cur = await conn.execute(
                """SELECT o.*, g.owner_tg_id, g.collection_slug, g.gift_number, g.model, g.status AS gift_status
                   FROM offers o JOIN gifts g ON g.id = o.gift_id
                   WHERE o.id = ?""",
                (offer_id,),
            )
            offer = await cur.fetchone()
            if not offer:
                raise MarketError("Offer not found.", 404)
            if offer["owner_tg_id"] != owner_tg_id:
                raise MarketError("Only the gift owner can accept this offer.", 403)
            if offer["status"] != "open":
                raise MarketError("Offer is no longer open.", 409)
            if offer["gift_status"] == "auction":
                lc = await conn.execute(
                    "SELECT highest_bid_nano FROM listings WHERE gift_id = ? AND status = 'active' AND kind = 'auction'",
                    (offer["gift_id"],),
                )
                lrow = await lc.fetchone()
                if lrow and lrow["highest_bid_nano"] > 0:
                    raise MarketError("Cannot accept offer while auction has active bids.", 409)

            upd = await conn.execute(
                "UPDATE offers SET status = 'accepted', resolved_at = ? WHERE id = ? AND status = 'open'",
                (now, offer_id),
            )
            if upd.rowcount != 1:
                raise MarketError("Offer already resolved.", 409)

            # Cancel any active fixed/zero-bid auction listing for this gift
            await conn.execute(
                "UPDATE listings SET status = 'cancelled' WHERE gift_id = ? AND status = 'active'",
                (offer["gift_id"],),
            )

            payout = await self._settle_trade_in_tx(
                conn=conn,
                seller_tg_id=owner_tg_id,
                buyer_tg_id=offer["buyer_tg_id"],
                gross_nano=offer["amount_nano"],
                gift_id=offer["gift_id"],
                collection_slug=offer["collection_slug"],
                event_type="offer_accepted",
                meta={"gift_number": offer["gift_number"], "model": offer["model"]},
                now=now,
                debit_from_frozen=True,
            )
            refunded = await self._refund_other_open_offers_in_tx(conn, offer["gift_id"], offer_id, now)
            return {"offer_id": offer_id, "gift_id": offer["gift_id"], "refunded_offers": refunded, **payout}

    async def cancel_or_decline_offer_atomic(self, actor_tg_id: int, offer_id: int) -> dict[str, Any]:
        now = _now_ts()
        async with self.write_tx() as conn:
            cur = await conn.execute(
                "SELECT o.*, g.owner_tg_id FROM offers o JOIN gifts g ON g.id = o.gift_id WHERE o.id = ?",
                (offer_id,),
            )
            offer = await cur.fetchone()
            if not offer:
                raise MarketError("Offer not found.", 404)
            is_buyer = offer["buyer_tg_id"] == actor_tg_id
            is_owner = offer["owner_tg_id"] == actor_tg_id
            if not (is_buyer or is_owner):
                raise MarketError("Not authorized to manage this offer.", 403)
            if offer["status"] != "open":
                raise MarketError("Offer is already closed.", 409)
            next_status = "cancelled" if is_buyer else "declined"
            upd = await conn.execute(
                "UPDATE offers SET status = ?, resolved_at = ? WHERE id = ? AND status = 'open'",
                (next_status, now, offer_id),
            )
            if upd.rowcount != 1:
                raise MarketError("Offer already resolved.", 409)
            await conn.execute(
                "UPDATE users SET frozen_nano = frozen_nano - ?, balance_nano = balance_nano + ? WHERE tg_id = ? AND frozen_nano >= ?",
                (offer["amount_nano"], offer["amount_nano"], offer["buyer_tg_id"], offer["amount_nano"]),
            )
            return {"offer_id": offer_id, "status": next_status, "unfrozen_nano": offer["amount_nano"]}

    async def list_user_offers(self, tg_id: int) -> dict[str, list[dict[str, Any]]]:
        conn = self._require_conn()
        inc_cur = await conn.execute(
            """SELECT o.*, g.gift_number, g.model, g.backdrop, g.backdrop_hex_a, g.backdrop_hex_b,
                      g.symbol, g.collection_slug, g.image_url, c.name AS collection_name, c.icon_key,
                      u.username AS buyer_username, u.first_name AS buyer_name
               FROM offers o
               JOIN gifts g ON g.id = o.gift_id
               JOIN collections c ON c.slug = g.collection_slug
               JOIN users u ON u.tg_id = o.buyer_tg_id
               WHERE g.owner_tg_id = ? AND o.status = 'open'
               ORDER BY o.created_at DESC""",
            (tg_id,),
        )
        out_cur = await conn.execute(
            """SELECT o.*, g.gift_number, g.model, g.backdrop, g.backdrop_hex_a, g.backdrop_hex_b,
                      g.symbol, g.collection_slug, g.image_url, c.name AS collection_name, c.icon_key,
                      u.username AS owner_username, u.first_name AS owner_name
               FROM offers o
               JOIN gifts g ON g.id = o.gift_id
               JOIN collections c ON c.slug = g.collection_slug
               JOIN users u ON u.tg_id = g.owner_tg_id
               WHERE o.buyer_tg_id = ?
               ORDER BY CASE WHEN o.status = 'open' THEN 0 ELSE 1 END, o.created_at DESC
               LIMIT 40""",
            (tg_id,),
        )
        return {
            "incoming": [dict(r) for r in await inc_cur.fetchall()],
            "outgoing": [dict(r) for r in await out_cur.fetchall()],
        }

    async def place_auction_bid_atomic(self, bidder_tg_id: int, listing_id: int, bid_nano: int) -> dict[str, Any]:
        now = _now_ts()
        async with self.write_tx() as conn:
            cur = await conn.execute(
                """SELECT l.*, g.collection_slug, g.gift_number, g.model
                   FROM listings l JOIN gifts g ON g.id = l.gift_id
                   WHERE l.id = ?""",
                (listing_id,),
            )
            listing = await cur.fetchone()
            if not listing:
                raise MarketError("Auction not found.", 404)
            if listing["status"] != "active" or listing["kind"] != "auction":
                raise MarketError("Auction is not active.", 409)
            if listing["ends_at"] and now >= listing["ends_at"]:
                raise MarketError("Auction has already ended.", 409)
            if listing["seller_tg_id"] == bidder_tg_id:
                raise MarketError("Cannot bid on your own auction.", 400)

            min_bid = (
                listing["highest_bid_nano"] + listing["min_step_nano"]
                if listing["highest_bid_nano"] > 0
                else listing["price_nano"]
            )
            if bid_nano < min_bid:
                raise MarketError(f"Minimum bid is {min_bid / NANO:.2f} TON.", 400)

            prev_bidder = listing["highest_bidder_tg_id"]
            prev_bid = int(listing["highest_bid_nano"])

            # Freeze new bidder balance
            deb = await conn.execute(
                "UPDATE users SET balance_nano = balance_nano - ?, frozen_nano = frozen_nano + ? WHERE tg_id = ? AND balance_nano >= ?",
                (bid_nano, bid_nano, bidder_tg_id, bid_nano),
            )
            if deb.rowcount != 1:
                raise MarketError("Insufficient available TON balance for bid.", 409)

            # Atomically unfreeze prior highest bidder
            if prev_bidder and prev_bid > 0:
                await conn.execute(
                    "UPDATE users SET frozen_nano = frozen_nano - ?, balance_nano = balance_nano + ? WHERE tg_id = ? AND frozen_nano >= ?",
                    (prev_bid, prev_bid, prev_bidder, prev_bid),
                )

            upd = await conn.execute(
                """UPDATE listings SET highest_bid_nano = ?, highest_bidder_tg_id = ?
                   WHERE id = ? AND status = 'active' AND kind = 'auction' AND highest_bid_nano = ?""",
                (bid_nano, bidder_tg_id, listing_id, prev_bid),
            )
            if upd.rowcount != 1:
                raise MarketError("Auction bid raced — please retry.", 409)

            await conn.execute(
                """INSERT INTO activity (event_type, gift_id, collection_slug, actor_tg_id, counterparty_tg_id, amount_nano, meta_json, created_at)
                   VALUES ('bid', ?, ?, ?, ?, ?, ?, ?)""",
                (listing["gift_id"], listing["collection_slug"], bidder_tg_id, prev_bidder, bid_nano, json.dumps({"gift_number": listing["gift_number"], "model": listing["model"]}), now),
            )
            return {
                "listing_id": listing_id,
                "highest_bid_nano": bid_nano,
                "previous_bidder_refunded": prev_bidder,
            }

    async def finalize_auction_atomic(self, actor_tg_id: int, listing_id: int, force_end: bool = False) -> dict[str, Any]:
        now = _now_ts()
        async with self.write_tx() as conn:
            cur = await conn.execute(
                """SELECT l.*, g.collection_slug, g.gift_number, g.model
                   FROM listings l JOIN gifts g ON g.id = l.gift_id
                   WHERE l.id = ?""",
                (listing_id,),
            )
            listing = await cur.fetchone()
            if not listing:
                raise MarketError("Auction not found.", 404)
            if listing["status"] != "active" or listing["kind"] != "auction":
                raise MarketError("Auction already finalized.", 409)
            if not force_end and listing["ends_at"] and now < listing["ends_at"]:
                raise MarketError("Auction has not ended yet.", 409)
            if force_end and listing["seller_tg_id"] != actor_tg_id:
                raise MarketError("Only seller can settle an auction early.", 403)

            if not listing["highest_bidder_tg_id"] or listing["highest_bid_nano"] <= 0:
                await conn.execute("UPDATE listings SET status = 'expired' WHERE id = ?", (listing_id,))
                await conn.execute("UPDATE gifts SET status = 'owned' WHERE id = ?", (listing["gift_id"],))
                return {"listing_id": listing_id, "status": "expired"}

            upd = await conn.execute(
                "UPDATE listings SET status = 'sold', sold_at = ? WHERE id = ? AND status = 'active'",
                (now, listing_id),
            )
            if upd.rowcount != 1:
                raise MarketError("Auction already finalized.", 409)
            payout = await self._settle_trade_in_tx(
                conn=conn,
                seller_tg_id=listing["seller_tg_id"],
                buyer_tg_id=listing["highest_bidder_tg_id"],
                gross_nano=listing["highest_bid_nano"],
                gift_id=listing["gift_id"],
                collection_slug=listing["collection_slug"],
                event_type="auction_settled",
                meta={"gift_number": listing["gift_number"], "model": listing["model"]},
                now=now,
                debit_from_frozen=True,
            )
            await self._refund_other_open_offers_in_tx(conn, listing["gift_id"], None, now)
            return {"listing_id": listing_id, "status": "sold", "winner_tg_id": listing["highest_bidder_tg_id"], **payout}

    async def list_giveaways(self, viewer_tg_id: int | None = None) -> list[dict[str, Any]]:
        conn = self._require_conn()
        cur = await conn.execute(
            """SELECT gw.id, gw.gift_id, gw.creator_tg_id, gw.title, gw.channel_username,
                      gw.ends_at, gw.status, gw.winner_tg_id, gw.min_volume_nano, gw.max_participants,
                      gw.draw_seed_hash, gw.draw_seed, gw.created_at,
                      g.gift_number, g.model, g.backdrop, g.backdrop_hex_a, g.backdrop_hex_b,
                      g.symbol, g.collection_slug, g.image_url, g.tme_url,
                      c.name AS collection_name, c.icon_key,
                      u.username AS creator_username, u.first_name AS creator_name,
                      w.username AS winner_username, w.first_name AS winner_name,
                      (SELECT COUNT(*) FROM giveaway_entries e WHERE e.giveaway_id = gw.id) AS entries_count
               FROM giveaways gw
               JOIN gifts g ON g.id = gw.gift_id
               JOIN collections c ON c.slug = g.collection_slug
               JOIN users u ON u.tg_id = gw.creator_tg_id
               LEFT JOIN users w ON w.tg_id = gw.winner_tg_id
               ORDER BY CASE WHEN gw.status = 'active' THEN 0 ELSE 1 END, gw.ends_at ASC
               LIMIT 40""",
        )
        rows = [dict(r) for r in await cur.fetchall()]
        for r in rows:
            # Provably Fair: never leak secret seed before the draw completes!
            if r["status"] != "drawn":
                r["draw_seed"] = ""
        if viewer_tg_id is not None and rows:
            ec = await conn.execute(
                "SELECT giveaway_id FROM giveaway_entries WHERE user_tg_id = ?",
                (viewer_tg_id,),
            )
            joined = {r["giveaway_id"] for r in await ec.fetchall()}
            for r in rows:
                r["joined"] = r["id"] in joined
        else:
            for r in rows:
                r["joined"] = False
        return rows

    async def get_giveaway(self, giveaway_id: int) -> dict[str, Any]:
        conn = self._require_conn()
        cur = await conn.execute("SELECT * FROM giveaways WHERE id = ?", (giveaway_id,))
        row = await cur.fetchone()
        if not row:
            raise MarketError("Giveaway not found.", 404)
        d = dict(row)
        if d["status"] != "drawn":
            d["draw_seed"] = ""
        return d

    async def create_giveaway_atomic(
        self,
        creator_tg_id: int,
        gift_id: int,
        title: str,
        channel_username: str = "",
        duration_hours: int = 24,
        min_volume_nano: int = 0,
        max_participants: int = 0,
    ) -> dict[str, Any]:
        clean_title = title.strip()[:80]
        if not clean_title:
            raise MarketError("Giveaway title is required.", 400)
        if not (1 <= duration_hours <= 336):
            raise MarketError("Duration must be 1–336 hours.", 400)
        if min_volume_nano < 0 or max_participants < 0 or max_participants > 100_000:
            raise MarketError("Invalid giveaway constraints.", 400)
        clean_channel = channel_username.strip()[:64]
        if clean_channel and not clean_channel.startswith("@"):
            clean_channel = "@" + clean_channel.lstrip("@")
        seed = secrets.token_hex(32)
        seed_hash = _hash_seed(seed)
        now = _now_ts()
        async with self.write_tx() as conn:
            cur = await conn.execute("SELECT * FROM gifts WHERE id = ?", (gift_id,))
            gift = await cur.fetchone()
            if not gift:
                raise MarketError("Gift not found.", 404)
            if gift["owner_tg_id"] != creator_tg_id:
                raise MarketError("Only the owner can create a giveaway.", 403)
            if gift["status"] != "owned":
                raise MarketError("Unlist the gift first before starting a giveaway.", 409)
            upd = await conn.execute(
                "UPDATE gifts SET status = 'giveaway' WHERE id = ? AND owner_tg_id = ? AND status = 'owned'",
                (gift_id, creator_tg_id),
            )
            if upd.rowcount != 1:
                raise MarketError("Gift state changed concurrently.", 409)
            ins = await conn.execute(
                """INSERT INTO giveaways (gift_id, creator_tg_id, title, channel_username, ends_at, status, min_volume_nano, max_participants, draw_seed_hash, draw_seed, created_at)
                   VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?)""",
                (gift_id, creator_tg_id, clean_title, clean_channel, now + duration_hours * 3600, min_volume_nano, max_participants, seed_hash, seed, now),
            )
            await conn.execute(
                """INSERT INTO activity (event_type, gift_id, collection_slug, actor_tg_id, amount_nano, meta_json, created_at)
                   VALUES ('giveaway_created', ?, ?, ?, 0, ?, ?)""",
                (gift_id, gift["collection_slug"], creator_tg_id, json.dumps({"title": clean_title, "gift_number": gift["gift_number"]}), now),
            )
            return {
                "giveaway_id": ins.lastrowid,
                "gift_id": gift_id,
                "title": clean_title,
                "channel_username": clean_channel,
                "draw_seed_hash": seed_hash,
            }

    async def join_giveaway_atomic(self, user_tg_id: int, giveaway_id: int) -> dict[str, Any]:
        now = _now_ts()
        async with self.write_tx() as conn:
            cur = await conn.execute("SELECT * FROM giveaways WHERE id = ?", (giveaway_id,))
            gw = await cur.fetchone()
            if not gw:
                raise MarketError("Giveaway not found.", 404)
            if gw["status"] != "active" or now >= gw["ends_at"]:
                raise MarketError("Giveaway is no longer accepting entries.", 409)

            if gw["min_volume_nano"] > 0:
                uc = await conn.execute("SELECT volume_nano FROM users WHERE tg_id = ?", (user_tg_id,))
                urow = await uc.fetchone()
                user_vol = int(urow["volume_nano"]) if urow else 0
                if user_vol < int(gw["min_volume_nano"]):
                    raise MarketError(
                        f"Requires at least {int(gw['min_volume_nano']) / NANO:.2f} TON trading volume.",
                        403,
                    )

            already_c = await conn.execute(
                "SELECT 1 FROM giveaway_entries WHERE giveaway_id = ? AND user_tg_id = ?",
                (giveaway_id, user_tg_id),
            )
            if await already_c.fetchone():
                cnt = await conn.execute("SELECT COUNT(*) FROM giveaway_entries WHERE giveaway_id = ?", (giveaway_id,))
                return {"giveaway_id": giveaway_id, "joined_now": False, "entries_count": (await cnt.fetchone())[0]}

            if gw["max_participants"] > 0:
                cnt0 = await conn.execute("SELECT COUNT(*) FROM giveaway_entries WHERE giveaway_id = ?", (giveaway_id,))
                if (await cnt0.fetchone())[0] >= int(gw["max_participants"]):
                    raise MarketError("Giveaway participant limit reached.", 409)

            ins = await conn.execute(
                "INSERT OR IGNORE INTO giveaway_entries (giveaway_id, user_tg_id, joined_at) VALUES (?, ?, ?)",
                (giveaway_id, user_tg_id, now),
            )
            cnt = await conn.execute("SELECT COUNT(*) FROM giveaway_entries WHERE giveaway_id = ?", (giveaway_id,))
            return {"giveaway_id": giveaway_id, "joined_now": ins.rowcount == 1, "entries_count": (await cnt.fetchone())[0]}

    async def draw_giveaway_atomic(self, actor_tg_id: int | None, giveaway_id: int) -> dict[str, Any]:
        now = _now_ts()
        async with self.write_tx() as conn:
            cur = await conn.execute(
                "SELECT gw.*, g.collection_slug, g.gift_number FROM giveaways gw JOIN gifts g ON g.id = gw.gift_id WHERE gw.id = ?",
                (giveaway_id,),
            )
            gw = await cur.fetchone()
            if not gw:
                raise MarketError("Giveaway not found.", 404)
            if gw["status"] != "active":
                raise MarketError("Giveaway already drawn.", 409)
            if actor_tg_id is not None and gw["creator_tg_id"] != actor_tg_id:
                raise MarketError("Only the giveaway creator can draw the winner.", 403)

            ec = await conn.execute(
                "SELECT user_tg_id FROM giveaway_entries WHERE giveaway_id = ? ORDER BY user_tg_id ASC",
                (giveaway_id,),
            )
            entrants = [int(r["user_tg_id"]) for r in await ec.fetchall()]
            if not entrants:
                await conn.execute("UPDATE giveaways SET status = 'cancelled' WHERE id = ?", (giveaway_id,))
                await conn.execute("UPDATE gifts SET status = 'owned' WHERE id = ?", (gw["gift_id"],))
                return {"giveaway_id": giveaway_id, "status": "cancelled", "winner_tg_id": None}

            draw_seed = str(gw["draw_seed"] or secrets.token_hex(32))
            draw_seed_hash = str(gw["draw_seed_hash"] or _hash_seed(draw_seed))
            digest = hashlib.sha256(f"{draw_seed}:{giveaway_id}".encode("ascii")).digest()
            winner_idx = int.from_bytes(digest[:8], "big") % len(entrants)
            winner = entrants[winner_idx]

            upd = await conn.execute(
                "UPDATE giveaways SET status = 'drawn', winner_tg_id = ?, draw_seed = ?, draw_seed_hash = ? WHERE id = ? AND status = 'active'",
                (winner, draw_seed, draw_seed_hash, giveaway_id),
            )
            if upd.rowcount != 1:
                raise MarketError("Giveaway already drawn.", 409)
            await conn.execute("UPDATE gifts SET owner_tg_id = ?, status = 'owned' WHERE id = ?", (winner, gw["gift_id"]))
            await self._refund_other_open_offers_in_tx(conn, gw["gift_id"], None, now)
            await conn.execute(
                """INSERT INTO activity (event_type, gift_id, collection_slug, actor_tg_id, counterparty_tg_id, amount_nano, meta_json, created_at)
                   VALUES ('giveaway_won', ?, ?, ?, ?, 0, ?, ?)""",
                (gw["gift_id"], gw["collection_slug"], winner, gw["creator_tg_id"], json.dumps({"title": gw["title"], "gift_number": gw["gift_number"]}), now),
            )
            return {
                "giveaway_id": giveaway_id,
                "status": "drawn",
                "winner_tg_id": winner,
                "winner_index": winner_idx,
                "entries_count": len(entrants),
                "draw_seed_hash": draw_seed_hash,
                "draw_seed": draw_seed,
            }

    async def list_activity(self, event_type: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        conn = self._require_conn()
        safe_limit = max(1, min(100, limit))
        if event_type and event_type != "all":
            cur = await conn.execute(
                """SELECT a.*, c.name AS collection_name, c.icon_key,
                          u.username AS actor_username, u.first_name AS actor_name,
                          u2.username AS counterparty_username, u2.first_name AS counterparty_name
                   FROM activity a
                   LEFT JOIN collections c ON c.slug = a.collection_slug
                   LEFT JOIN users u ON u.tg_id = a.actor_tg_id
                   LEFT JOIN users u2 ON u2.tg_id = a.counterparty_tg_id
                   WHERE a.event_type = ?
                   ORDER BY a.created_at DESC LIMIT ?""",
                (event_type, safe_limit),
            )
        else:
            cur = await conn.execute(
                """SELECT a.*, c.name AS collection_name, c.icon_key,
                          u.username AS actor_username, u.first_name AS actor_name,
                          u2.username AS counterparty_username, u2.first_name AS counterparty_name
                   FROM activity a
                   LEFT JOIN collections c ON c.slug = a.collection_slug
                   LEFT JOIN users u ON u.tg_id = a.actor_tg_id
                   LEFT JOIN users u2 ON u2.tg_id = a.counterparty_tg_id
                   ORDER BY a.created_at DESC LIMIT ?""",
                (safe_limit,),
            )
        out: list[dict[str, Any]] = []
        for r in await cur.fetchall():
            d = dict(r)
            try:
                d["meta"] = json.loads(d.pop("meta_json") or "{}")
            except json.JSONDecodeError:
                d["meta"] = {}
            out.append(d)
        return out

    async def credit_ton_deposit_atomic(
        self,
        tx_hash: str,
        user_tg_id: int,
        amount_nano: int,
        memo: str = "",
    ) -> dict[str, Any]:
        clean_hash = tx_hash.strip()
        if not clean_hash:
            raise MarketError("tx_hash is required.", 400)
        if amount_nano <= 0:
            raise MarketError("Deposit amount must be positive.", 400)
        now = _now_ts()
        async with self.write_tx() as conn:
            uc = await conn.execute("SELECT tg_id FROM users WHERE tg_id = ?", (user_tg_id,))
            if not await uc.fetchone():
                await conn.execute(
                    "INSERT INTO users (tg_id, username, first_name, ref_code, created_at) VALUES (?, '', ?, ?, ?)",
                    (user_tg_id, f"User {user_tg_id}", _gen_ref_code(user_tg_id), now),
                )
            try:
                await conn.execute(
                    "INSERT INTO ton_deposits (tx_hash, user_tg_id, amount_nano, memo, created_at) VALUES (?, ?, ?, ?, ?)",
                    (clean_hash, user_tg_id, amount_nano, memo[:120], now),
                )
            except aiosqlite.IntegrityError:
                return {"credited": False, "duplicate": True, "tx_hash": clean_hash}

            await conn.execute(
                "UPDATE users SET balance_nano = balance_nano + ? WHERE tg_id = ?",
                (amount_nano, user_tg_id),
            )
            await conn.execute(
                """INSERT INTO activity (event_type, actor_tg_id, amount_nano, meta_json, created_at)
                   VALUES ('ton_deposit', ?, ?, ?, ?)""",
                (user_tg_id, amount_nano, json.dumps({"tx_hash": clean_hash[:18]}), now),
            )
            return {"credited": True, "duplicate": False, "tx_hash": clean_hash, "amount_nano": amount_nano}

    async def request_ton_withdrawal_atomic(
        self,
        user_tg_id: int,
        to_address: str,
        amount_nano: int,
    ) -> dict[str, Any]:
        addr = to_address.strip()
        if not validate_ton_address(addr):
            raise MarketError("Invalid TON wallet address format.", 400)
        if amount_nano < self.min_withdraw_nano:
            raise MarketError(f"Minimum withdrawal is {self.min_withdraw_nano / NANO:.2f} TON.", 400)
        now = _now_ts()
        async with self.write_tx() as conn:
            deb = await conn.execute(
                "UPDATE users SET balance_nano = balance_nano - ? WHERE tg_id = ? AND balance_nano >= ?",
                (amount_nano, user_tg_id, amount_nano),
            )
            if deb.rowcount != 1:
                raise MarketError("Insufficient available TON balance.", 409)
            ins = await conn.execute(
                "INSERT INTO ton_withdrawals (user_tg_id, to_address, amount_nano, status, created_at) VALUES (?, ?, ?, 'pending', ?)",
                (user_tg_id, addr, amount_nano, now),
            )
            await conn.execute(
                """INSERT INTO activity (event_type, actor_tg_id, amount_nano, meta_json, created_at)
                   VALUES ('ton_withdraw', ?, ?, ?, ?)""",
                (user_tg_id, amount_nano, json.dumps({"to": addr[:12] + "..."}), now),
            )
            return {"withdrawal_id": ins.lastrowid, "to_address": addr, "amount_nano": amount_nano, "status": "pending"}

    async def credit_relayer_gift_deposit_atomic(
        self,
        external_id: str,
        user_tg_id: int,
        collection_slug: str,
        gift_number: int,
        model: str,
        backdrop: str,
        symbol: str,
    ) -> dict[str, Any]:
        now = _now_ts()
        async with self.write_tx() as conn:
            dup = await conn.execute(
                "SELECT gift_id FROM gift_transfers WHERE external_id = ?",
                (external_id.strip(),),
            )
            existing = await dup.fetchone()
            if existing:
                return {"created": False, "duplicate": True, "gift_id": existing["gift_id"]}

            uc = await conn.execute("SELECT tg_id FROM users WHERE tg_id = ?", (user_tg_id,))
            if not await uc.fetchone():
                await conn.execute(
                    "INSERT INTO users (tg_id, username, first_name, ref_code, created_at) VALUES (?, '', ?, ?, ?)",
                    (user_tg_id, f"User {user_tg_id}", _gen_ref_code(user_tg_id), now),
                )
            cc = await conn.execute("SELECT slug FROM collections WHERE slug = ?", (collection_slug,))
            if not await cc.fetchone():
                await conn.execute(
                    "INSERT INTO collections (slug, name, icon_key, supply, sort_order) VALUES (?, ?, 'gem', 1000, 99)",
                    (collection_slug, collection_slug.replace("-", " ").title()),
                )

            bd_name, hex_a, hex_b, bd_bps = SEED_BACKDROPS[hash(backdrop) % len(SEED_BACKDROPS)]
            cur = await conn.execute(
                """INSERT INTO gifts (collection_slug, gift_number, model, model_rarity_bps, backdrop, backdrop_hex_a, backdrop_hex_b, backdrop_rarity_bps, symbol, symbol_rarity_bps, owner_tg_id, status, created_at)
                   VALUES (?, ?, ?, 200, ?, ?, ?, ?, ?, 150, ?, 'owned', ?)""",
                (collection_slug, gift_number, model, backdrop or bd_name, hex_a, hex_b, bd_bps, symbol, user_tg_id, now),
            )
            gift_id = cur.lastrowid
            await conn.execute(
                "INSERT INTO gift_transfers (external_id, gift_id, user_tg_id, direction, status, created_at) VALUES (?, ?, ?, 'deposit', 'completed', ?)",
                (external_id.strip(), gift_id, user_tg_id, now),
            )
            await conn.execute(
                """INSERT INTO activity (event_type, gift_id, collection_slug, actor_tg_id, amount_nano, meta_json, created_at)
                   VALUES ('gift_deposited', ?, ?, ?, 0, ?, ?)""",
                (gift_id, collection_slug, user_tg_id, json.dumps({"gift_number": gift_number, "model": model}), now),
            )
            return {"created": True, "duplicate": False, "gift_id": gift_id}

    async def request_gift_withdraw_atomic(self, user_tg_id: int, gift_id: int) -> dict[str, Any]:
        now = _now_ts()
        async with self.write_tx() as conn:
            cur = await conn.execute("SELECT * FROM gifts WHERE id = ?", (gift_id,))
            gift = await cur.fetchone()
            if not gift:
                raise MarketError("Gift not found.", 404)
            if gift["owner_tg_id"] != user_tg_id:
                raise MarketError("Only the owner can withdraw this gift.", 403)
            if gift["status"] != "owned":
                raise MarketError("Unlist or close giveaway before withdrawing.", 409)
            upd = await conn.execute(
                "UPDATE gifts SET status = 'withdrawing' WHERE id = ? AND owner_tg_id = ? AND status = 'owned'",
                (gift_id, user_tg_id),
            )
            if upd.rowcount != 1:
                raise MarketError("Gift state changed concurrently.", 409)
            ext_id = f"wd_{gift_id}_{secrets.token_hex(6)}"
            await conn.execute(
                "INSERT INTO gift_transfers (external_id, gift_id, user_tg_id, direction, status, created_at) VALUES (?, ?, ?, 'withdraw', 'pending', ?)",
                (ext_id, gift_id, user_tg_id, now),
            )
            await self._refund_other_open_offers_in_tx(conn, gift_id, None, now)
            return {"gift_id": gift_id, "external_id": ext_id, "status": "withdrawing"}

    async def get_admin_stats(self) -> dict[str, Any]:
        conn = self._require_conn()
        stats: dict[str, Any] = {}
        for key, sql in [
            ("users_count", "SELECT COUNT(*) FROM users"),
            ("gifts_count", "SELECT COUNT(*) FROM gifts"),
            ("active_listings", "SELECT COUNT(*) FROM listings WHERE status = 'active'"),
            ("open_offers", "SELECT COUNT(*) FROM offers WHERE status = 'open'"),
            ("active_giveaways", "SELECT COUNT(*) FROM giveaways WHERE status = 'active'"),
            ("pending_withdrawals", "SELECT COUNT(*) FROM ton_withdrawals WHERE status = 'pending'"),
            ("total_volume_nano", "SELECT COALESCE(SUM(amount_nano), 0) FROM activity WHERE event_type IN ('sold','offer_accepted','auction_settled')"),
            ("total_deposits_nano", "SELECT COALESCE(SUM(amount_nano), 0) FROM ton_deposits"),
            ("total_invoice_deposits_nano", "SELECT COALESCE(SUM(amount_nano), 0) FROM deposit_invoices WHERE status = 'paid'"),
        ]:
            cur = await conn.execute(sql)
            stats[key] = (await cur.fetchone())[0]
        return stats

    # ---- Real NFT Parser & Artwork Sync ----

    async def get_collection_by_slug(self, slug: str) -> dict[str, Any] | None:
        conn = self._require_conn()
        cur = await conn.execute("SELECT * FROM collections WHERE slug = ?", (slug,))
        row = await cur.fetchone()
        return dict(row) if row else None

    async def update_gift_artwork(
        self,
        gift_id: int,
        image_url: str,
        tme_url: str = "",
        nft_address: str = "",
        onchain_owner: str = "",
    ) -> None:
        async with self.write_tx() as conn:
            await conn.execute(
                """UPDATE gifts
                   SET image_url = CASE WHEN ? != '' THEN ? ELSE image_url END,
                       tme_url = CASE WHEN ? != '' THEN ? ELSE tme_url END,
                       nft_address = CASE WHEN ? != '' THEN ? ELSE nft_address END,
                       onchain_owner = CASE WHEN ? != '' THEN ? ELSE onchain_owner END
                   WHERE id = ?""",
                (image_url, image_url, tme_url, tme_url, nft_address, nft_address, onchain_owner, onchain_owner, gift_id),
            )

    async def enrich_collection_artwork(self, collection_slug: str, items: list[dict[str, Any]]) -> int:
        """Apply real 500x500 HD NFT artwork from TonAPI to existing seeded gifts in this collection."""
        if not items:
            return 0
        updated = 0
        async with self.write_tx() as conn:
            cur = await conn.execute(
                "SELECT id, gift_number, image_url FROM gifts WHERE collection_slug = ? ORDER BY id ASC",
                (collection_slug,),
            )
            gifts = [dict(r) for r in await cur.fetchall()]
            by_num = {int(it["gift_number"]): it for it in items if it.get("gift_number")}
            for idx, g in enumerate(gifts):
                src = by_num.get(int(g["gift_number"]))
                if src is None:
                    src = items[idx % len(items)]
                img = str(src.get("image_url") or "")
                if not img:
                    continue
                tme = str(src.get("tme_url") or f"https://t.me/nft/{COLLECTION_BY_SLUG[collection_slug][5]}-{g['gift_number']}")
                addr = str(src.get("nft_address") or "") if int(src.get("gift_number", -1)) == int(g["gift_number"]) else ""
                owner = str(src.get("onchain_owner") or "") if addr else ""
                await conn.execute(
                    """UPDATE gifts
                       SET image_url = ?,
                           tme_url = CASE WHEN tme_url = '' THEN ? ELSE tme_url END,
                           nft_address = CASE WHEN ? != '' THEN ? ELSE nft_address END,
                           onchain_owner = CASE WHEN ? != '' THEN ? ELSE onchain_owner END
                       WHERE id = ?""",
                    (img, tme, addr, addr, owner, owner, g["id"]),
                )
                updated += 1
        return updated

    async def upsert_parsed_gift_atomic(
        self,
        owner_tg_id: int,
        collection_slug: str,
        collection_name: str,
        tme_slug: str,
        gift_number: int,
        model: str,
        model_rarity_bps: int,
        backdrop: str,
        backdrop_rarity_bps: int,
        symbol: str,
        symbol_rarity_bps: int,
        image_url: str,
        tme_url: str,
        nft_address: str = "",
        onchain_owner: str = "",
        supply: int = 0,
        source: str = "tme",
        list_price_nano: int | None = None,
    ) -> dict[str, Any]:
        now = _now_ts()
        bd_name, hex_a, hex_b, default_bd_bps = backdrop_hex_pair(backdrop)
        async with self.write_tx() as conn:
            uc = await conn.execute("SELECT tg_id FROM users WHERE tg_id = ?", (owner_tg_id,))
            if not await uc.fetchone():
                await conn.execute(
                    "INSERT INTO users (tg_id, username, first_name, ref_code, created_at) VALUES (?, '', ?, ?, ?)",
                    (owner_tg_id, f"User {owner_tg_id}", _gen_ref_code(owner_tg_id), now),
                )
            cc = await conn.execute("SELECT slug FROM collections WHERE slug = ?", (collection_slug,))
            if not await cc.fetchone():
                await conn.execute(
                    "INSERT INTO collections (slug, name, icon_key, supply, sort_order, tme_slug, contract_address) VALUES (?, ?, 'gem', ?, 50, ?, '')",
                    (collection_slug, collection_name or collection_slug.replace("-", " ").title(), max(1, supply), tme_slug),
                )
            elif supply > 0:
                await conn.execute("UPDATE collections SET supply = ? WHERE slug = ? AND supply < ?", (supply, collection_slug, supply))

            existing_c = await conn.execute(
                "SELECT * FROM gifts WHERE collection_slug = ? AND gift_number = ?",
                (collection_slug, gift_number),
            )
            existing = await existing_c.fetchone()
            if existing:
                await conn.execute(
                    """UPDATE gifts
                       SET model = ?, model_rarity_bps = ?, backdrop = ?, backdrop_hex_a = ?, backdrop_hex_b = ?,
                           backdrop_rarity_bps = ?, symbol = ?, symbol_rarity_bps = ?,
                           image_url = CASE WHEN ? != '' THEN ? ELSE image_url END,
                           tme_url = CASE WHEN ? != '' THEN ? ELSE tme_url END,
                           nft_address = CASE WHEN ? != '' THEN ? ELSE nft_address END,
                           onchain_owner = CASE WHEN ? != '' THEN ? ELSE onchain_owner END,
                           source = ?
                       WHERE id = ?""",
                    (
                        model,
                        max(1, model_rarity_bps),
                        backdrop or bd_name,
                        hex_a,
                        hex_b,
                        max(1, backdrop_rarity_bps or default_bd_bps),
                        symbol,
                        max(1, symbol_rarity_bps),
                        image_url,
                        image_url,
                        tme_url,
                        tme_url,
                        nft_address,
                        nft_address,
                        onchain_owner,
                        onchain_owner,
                        source,
                        existing["id"],
                    ),
                )
                return {"gift_id": existing["id"], "created": False, "updated": True, "listing_id": None}

            ins = await conn.execute(
                """INSERT INTO gifts (collection_slug, gift_number, model, model_rarity_bps, backdrop, backdrop_hex_a, backdrop_hex_b, backdrop_rarity_bps, symbol, symbol_rarity_bps, owner_tg_id, status, image_url, tme_url, nft_address, onchain_owner, source, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'owned', ?, ?, ?, ?, ?, ?)""",
                (
                    collection_slug,
                    gift_number,
                    model,
                    max(1, model_rarity_bps),
                    backdrop or bd_name,
                    hex_a,
                    hex_b,
                    max(1, backdrop_rarity_bps or default_bd_bps),
                    symbol,
                    max(1, symbol_rarity_bps),
                    owner_tg_id,
                    image_url,
                    tme_url,
                    nft_address,
                    onchain_owner,
                    source,
                    now,
                ),
            )
            gift_id = ins.lastrowid
            listing_id: int | None = None
            if list_price_nano and list_price_nano >= 100_000_000:
                min_step = max(100_000_000, list_price_nano // 20)
                lins = await conn.execute(
                    """INSERT INTO listings (gift_id, seller_tg_id, kind, price_nano, min_step_nano, ends_at, status, created_at)
                       VALUES (?, ?, 'fixed', ?, ?, NULL, 'active', ?)""",
                    (gift_id, owner_tg_id, list_price_nano, min_step, now),
                )
                listing_id = lins.lastrowid
                await conn.execute("UPDATE gifts SET status = 'listed' WHERE id = ?", (gift_id,))
                await conn.execute(
                    """INSERT INTO activity (event_type, gift_id, collection_slug, actor_tg_id, amount_nano, meta_json, created_at)
                       VALUES ('listed', ?, ?, ?, ?, ?, ?)""",
                    (gift_id, collection_slug, owner_tg_id, list_price_nano, json.dumps({"gift_number": gift_number, "model": model, "source": source}), now),
                )
            else:
                await conn.execute(
                    """INSERT INTO activity (event_type, gift_id, collection_slug, actor_tg_id, amount_nano, meta_json, created_at)
                       VALUES ('gift_imported', ?, ?, ?, 0, ?, ?)""",
                    (gift_id, collection_slug, owner_tg_id, json.dumps({"gift_number": gift_number, "model": model, "source": source}), now),
                )
            return {"gift_id": gift_id, "created": True, "updated": False, "listing_id": listing_id}

    async def get_collection_sales_history(self, collection_slug: str, limit: int = 12) -> list[dict[str, Any]]:
        conn = self._require_conn()
        safe_limit = max(2, min(50, limit))
        cur = await conn.execute(
            """SELECT amount_nano, event_type, created_at, meta_json
               FROM activity
               WHERE collection_slug = ? AND event_type IN ('sold', 'offer_accepted', 'auction_settled') AND amount_nano > 0
               ORDER BY created_at ASC LIMIT ?""",
            (collection_slug, safe_limit),
        )
        rows = [dict(r) for r in await cur.fetchall()]
        # Include active listing prices if sales history has fewer than 2 points so chart stays meaningful
        if len(rows) < 2:
            lc = await conn.execute(
                """SELECT l.price_nano AS amount_nano, 'listed' AS event_type, l.created_at
                   FROM listings l JOIN gifts g ON g.id = l.gift_id
                   WHERE g.collection_slug = ? AND l.status = 'active'
                   ORDER BY l.created_at ASC LIMIT ?""",
                (collection_slug, safe_limit),
            )
            rows.extend([dict(r) for r in await lc.fetchall()])
        return [
            {
                "amount_nano": int(r["amount_nano"]),
                "event_type": r["event_type"],
                "created_at": int(r["created_at"]),
            }
            for r in rows
        ]

    # ---- Multi-Rail Invoices (CryptoBot / Telegram Stars) & Unified History ----

    async def create_deposit_invoice_atomic(
        self,
        provider: str,
        external_id: str,
        user_tg_id: int,
        amount_nano: int,
        pay_amount_text: str,
        pay_currency: str,
        pay_url: str = "",
    ) -> dict[str, Any]:
        if provider not in {"ton", "cryptobot", "stars"}:
            raise MarketError("Unsupported payment provider.", 400)
        if amount_nano <= 0:
            raise MarketError("Invoice amount must be positive.", 400)
        now = _now_ts()
        async with self.write_tx() as conn:
            ins = await conn.execute(
                """INSERT INTO deposit_invoices (provider, external_id, user_tg_id, amount_nano, pay_amount_text, pay_currency, pay_url, status, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?)""",
                (provider, external_id.strip(), user_tg_id, amount_nano, pay_amount_text, pay_currency, pay_url, now),
            )
            return {
                "invoice_id": ins.lastrowid,
                "provider": provider,
                "external_id": external_id.strip(),
                "amount_nano": amount_nano,
                "pay_amount_text": pay_amount_text,
                "pay_currency": pay_currency,
                "pay_url": pay_url,
                "status": "pending",
                "created_at": now,
            }

    async def get_deposit_invoice(self, invoice_id: int, user_tg_id: int | None = None) -> dict[str, Any] | None:
        conn = self._require_conn()
        if user_tg_id is not None:
            cur = await conn.execute("SELECT * FROM deposit_invoices WHERE id = ? AND user_tg_id = ?", (invoice_id, user_tg_id))
        else:
            cur = await conn.execute("SELECT * FROM deposit_invoices WHERE id = ?", (invoice_id,))
        row = await cur.fetchone()
        return dict(row) if row else None

    async def get_deposit_invoice_by_external(self, provider: str, external_id: str) -> dict[str, Any] | None:
        conn = self._require_conn()
        cur = await conn.execute(
            "SELECT * FROM deposit_invoices WHERE provider = ? AND external_id = ?",
            (provider, external_id.strip()),
        )
        row = await cur.fetchone()
        return dict(row) if row else None

    async def settle_deposit_invoice_atomic(
        self,
        provider: str,
        external_id: str,
        expected_amount_nano: int | None = None,
    ) -> dict[str, Any]:
        now = _now_ts()
        ext = external_id.strip()
        async with self.write_tx() as conn:
            cur = await conn.execute(
                "SELECT * FROM deposit_invoices WHERE provider = ? AND external_id = ?",
                (provider, ext),
            )
            inv = await cur.fetchone()
            if not inv:
                return {"credited": False, "not_found": True, "external_id": ext}
            if expected_amount_nano is not None and int(inv["amount_nano"]) != int(expected_amount_nano):
                return {"credited": False, "amount_mismatch": True, "external_id": ext}
            upd = await conn.execute(
                "UPDATE deposit_invoices SET status = 'paid', paid_at = ? WHERE id = ? AND status = 'pending'",
                (now, inv["id"]),
            )
            if upd.rowcount != 1:
                return {"credited": False, "duplicate": True, "invoice_id": inv["id"], "status": inv["status"]}

            await conn.execute(
                "UPDATE users SET balance_nano = balance_nano + ? WHERE tg_id = ?",
                (inv["amount_nano"], inv["user_tg_id"]),
            )
            ev = "stars_deposit" if provider == "stars" else "cryptobot_deposit" if provider == "cryptobot" else "ton_deposit"
            await conn.execute(
                """INSERT INTO activity (event_type, actor_tg_id, amount_nano, meta_json, created_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (ev, inv["user_tg_id"], inv["amount_nano"], json.dumps({"provider": provider, "ext": ext[:18]}), now),
            )
            return {
                "credited": True,
                "duplicate": False,
                "invoice_id": inv["id"],
                "user_tg_id": inv["user_tg_id"],
                "amount_nano": int(inv["amount_nano"]),
                "status": "paid",
            }

    async def list_user_wallet_transactions(self, tg_id: int, limit: int = 30) -> list[dict[str, Any]]:
        conn = self._require_conn()
        txs: list[dict[str, Any]] = []
        dc = await conn.execute(
            "SELECT tx_hash, amount_nano, memo, created_at FROM ton_deposits WHERE user_tg_id = ? ORDER BY created_at DESC LIMIT ?",
            (tg_id, limit),
        )
        for r in await dc.fetchall():
            txs.append({
                "kind": "deposit",
                "provider": "ton",
                "amount_nano": int(r["amount_nano"]),
                "status": "paid",
                "ref": str(r["tx_hash"])[:16],
                "created_at": int(r["created_at"]),
            })
        ic = await conn.execute(
            "SELECT id, provider, external_id, amount_nano, pay_amount_text, pay_currency, status, created_at FROM deposit_invoices WHERE user_tg_id = ? ORDER BY created_at DESC LIMIT ?",
            (tg_id, limit),
        )
        for r in await ic.fetchall():
            txs.append({
                "kind": "invoice",
                "invoice_id": int(r["id"]),
                "provider": r["provider"],
                "amount_nano": int(r["amount_nano"]),
                "pay_text": f"{r['pay_amount_text']} {r['pay_currency']}".strip(),
                "status": r["status"],
                "ref": str(r["external_id"])[:16],
                "created_at": int(r["created_at"]),
            })
        wc = await conn.execute(
            "SELECT id, to_address, amount_nano, status, created_at FROM ton_withdrawals WHERE user_tg_id = ? ORDER BY created_at DESC LIMIT ?",
            (tg_id, limit),
        )
        for r in await wc.fetchall():
            txs.append({
                "kind": "withdraw",
                "provider": "ton",
                "amount_nano": int(r["amount_nano"]),
                "status": r["status"],
                "ref": str(r["to_address"])[:12] + "...",
                "created_at": int(r["created_at"]),
            })
        txs.sort(key=lambda x: x["created_at"], reverse=True)
        return txs[:limit]

    # ---- Admin Withdrawal Queue ----

    async def list_pending_withdrawals(self) -> list[dict[str, Any]]:
        conn = self._require_conn()
        cur = await conn.execute(
            """SELECT w.*, u.username, u.first_name
               FROM ton_withdrawals w JOIN users u ON u.tg_id = w.user_tg_id
               WHERE w.status = 'pending'
               ORDER BY w.created_at ASC LIMIT 100"""
        )
        return [dict(r) for r in await cur.fetchall()]

    async def process_withdrawal_atomic(self, withdrawal_id: int, new_status: str) -> dict[str, Any]:
        if new_status not in {"sent", "failed"}:
            raise MarketError("Status must be 'sent' or 'failed'.", 400)
        async with self.write_tx() as conn:
            cur = await conn.execute("SELECT * FROM ton_withdrawals WHERE id = ?", (withdrawal_id,))
            wd = await cur.fetchone()
            if not wd:
                raise MarketError("Withdrawal not found.", 404)
            upd = await conn.execute(
                "UPDATE ton_withdrawals SET status = ? WHERE id = ? AND status = 'pending'",
                (new_status, withdrawal_id),
            )
            if upd.rowcount != 1:
                raise MarketError("Withdrawal already processed.", 409)
            if new_status == "failed":
                await conn.execute(
                    "UPDATE users SET balance_nano = balance_nano + ? WHERE tg_id = ?",
                    (wd["amount_nano"], wd["user_tg_id"]),
                )
            return {
                "withdrawal_id": withdrawal_id,
                "user_tg_id": int(wd["user_tg_id"]),
                "amount_nano": int(wd["amount_nano"]),
                "status": new_status,
                "refunded": new_status == "failed",
            }

    # ---- Background Settlement Workers (injectable now_ts for deterministic tests) ----

    async def settle_expired_auctions(self, now_ts: int | None = None) -> list[dict[str, Any]]:
        now = _now_ts() if now_ts is None else now_ts
        conn = self._require_conn()
        cur = await conn.execute(
            "SELECT id, seller_tg_id FROM listings WHERE status = 'active' AND kind = 'auction' AND ends_at IS NOT NULL AND ends_at <= ?",
            (now,),
        )
        due = await cur.fetchall()
        results: list[dict[str, Any]] = []
        for row in due:
            try:
                res = await self.finalize_auction_atomic(int(row["seller_tg_id"]), int(row["id"]), force_end=True)
                results.append(res)
            except MarketError:
                continue
        return results

    async def draw_expired_giveaways(self, now_ts: int | None = None) -> list[dict[str, Any]]:
        now = _now_ts() if now_ts is None else now_ts
        conn = self._require_conn()
        cur = await conn.execute(
            "SELECT id FROM giveaways WHERE status = 'active' AND ends_at <= ?",
            (now,),
        )
        due = await cur.fetchall()
        results: list[dict[str, Any]] = []
        for row in due:
            try:
                res = await self.draw_giveaway_atomic(None, int(row["id"]))
                results.append(res)
            except MarketError:
                continue
        return results

    async def expire_stale_offers(self, now_ts: int | None = None) -> list[dict[str, Any]]:
        now = _now_ts() if now_ts is None else now_ts
        refunded: list[dict[str, Any]] = []
        async with self.write_tx() as conn:
            cur = await conn.execute(
                "SELECT id, buyer_tg_id, amount_nano, gift_id FROM offers WHERE status = 'open' AND expires_at > 0 AND expires_at <= ?",
                (now,),
            )
            due = await cur.fetchall()
            for row in due:
                upd = await conn.execute(
                    "UPDATE offers SET status = 'refunded', resolved_at = ? WHERE id = ? AND status = 'open'",
                    (now, row["id"]),
                )
                if upd.rowcount == 1:
                    await conn.execute(
                        "UPDATE users SET frozen_nano = frozen_nano - ?, balance_nano = balance_nano + ? WHERE tg_id = ? AND frozen_nano >= ?",
                        (row["amount_nano"], row["amount_nano"], row["buyer_tg_id"], row["amount_nano"]),
                    )
                    refunded.append({
                        "offer_id": int(row["id"]),
                        "buyer_tg_id": int(row["buyer_tg_id"]),
                        "amount_nano": int(row["amount_nano"]),
                        "gift_id": int(row["gift_id"]),
                    })
        return refunded
