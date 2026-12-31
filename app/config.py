from __future__ import annotations

import os
from dataclasses import dataclass, field


def _parse_bool(raw: str | None, default: bool = False) -> bool:
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int_set(raw: str | None) -> frozenset[int]:
    if not raw:
        return frozenset()
    out: set[int] = set()
    for part in raw.split(","):
        p = part.strip()
        if not p:
            continue
        if p.lstrip("-").isdigit():
            out.add(int(p))
    return frozenset(out)


@dataclass(frozen=True)
class Settings:
    app_env: str = "dev"
    demo_mode: bool = True
    bot_token: str = ""
    bot_username: str = "mrkt_clone_bot"
    webapp_url: str = "http://127.0.0.1:8080"
    database_path: str = "data/mrkt.db"
    merchant_ton_address: str = ""
    tonapi_url: str = "https://tonapi.io"
    tonapi_key: str = ""
    ton_poll_interval_sec: int = 15
    relayer_hmac_secret: str = ""
    cryptobot_api_token: str = ""
    cryptobot_api_url: str = "https://pay.crypt.bot/api"
    stars_to_nanoton_rate: int = 10_000_000   # 0.01 TON per 1 Telegram Star
    enable_live_sync: bool = True
    offer_ttl_hours: int = 72
    admin_ids: frozenset[int] = field(default_factory=frozenset)
    market_fee_bps: int = 500            # 5.00%
    referral_fee_share_bps: int = 2000   # 20% of market fee
    min_withdraw_ton_nano: int = 1_000_000_000  # 1.00 TON
    demo_faucet_ton_nano: int = 10_000_000_000  # 10.00 TON
    enable_demo_faucet: bool = False
    init_data_max_age_sec: int = 86_400

    @classmethod
    def from_env(cls) -> Settings:
        s = cls(
            app_env=os.getenv("APP_ENV", "dev").strip().lower() or "dev",
            demo_mode=_parse_bool(os.getenv("DEMO_MODE"), default=True),
            bot_token=os.getenv("BOT_TOKEN", "").strip(),
            bot_username=os.getenv("BOT_USERNAME", "mrkt_clone_bot").strip().lstrip("@"),
            webapp_url=os.getenv("WEBAPP_URL", "http://127.0.0.1:8080").strip().rstrip("/"),
            database_path=os.getenv("DATABASE_PATH", "data/mrkt.db").strip(),
            merchant_ton_address=os.getenv("MERCHANT_TON_ADDRESS", "").strip(),
            tonapi_url=os.getenv("TONAPI_URL", "https://tonapi.io").strip().rstrip("/"),
            tonapi_key=os.getenv("TONAPI_KEY", "").strip(),
            ton_poll_interval_sec=max(5, int(os.getenv("TON_POLL_INTERVAL_SEC", "15"))),
            relayer_hmac_secret=os.getenv("RELAYER_HMAC_SECRET", "").strip(),
            cryptobot_api_token=os.getenv("CRYPTOBOT_API_TOKEN", "").strip(),
            cryptobot_api_url=os.getenv("CRYPTOBOT_API_URL", "https://pay.crypt.bot/api").strip().rstrip("/"),
            stars_to_nanoton_rate=int(os.getenv("STARS_TO_NANOTON_RATE", "10000000")),
            enable_live_sync=_parse_bool(os.getenv("ENABLE_LIVE_SYNC"), default=True),
            offer_ttl_hours=int(os.getenv("OFFER_TTL_HOURS", "72")),
            admin_ids=_parse_int_set(os.getenv("ADMIN_IDS")),
            market_fee_bps=int(os.getenv("MARKET_FEE_BPS", "500")),
            referral_fee_share_bps=int(os.getenv("REFERRAL_FEE_SHARE_BPS", "2000")),
            min_withdraw_ton_nano=int(os.getenv("MIN_WITHDRAW_TON_NANO", "1000000000")),
            demo_faucet_ton_nano=int(os.getenv("DEMO_FAUCET_TON_NANO", "10000000000")),
            enable_demo_faucet=_parse_bool(os.getenv("ENABLE_DEMO_FAUCET"), default=False),
            init_data_max_age_sec=int(os.getenv("INIT_DATA_MAX_AGE_SEC", "86400")),
        )
        s.validate()
        return s

    def validate(self) -> None:
        if not (0 <= self.market_fee_bps <= 2000):
            raise ValueError("MARKET_FEE_BPS must be between 0 and 2000 (0%..20%).")
        if not (0 <= self.referral_fee_share_bps <= 10000):
            raise ValueError("REFERRAL_FEE_SHARE_BPS must be between 0 and 10000 (0%..100%).")
        if self.min_withdraw_ton_nano <= 0:
            raise ValueError("MIN_WITHDRAW_TON_NANO must be positive.")
        if self.stars_to_nanoton_rate <= 0:
            raise ValueError("STARS_TO_NANOTON_RATE must be positive.")
        if not (1 <= self.offer_ttl_hours <= 720):
            raise ValueError("OFFER_TTL_HOURS must be between 1 and 720.")
        if self.app_env == "prod":
            if self.demo_mode:
                raise RuntimeError("DEMO_MODE=true is forbidden when APP_ENV=prod.")
            if self.enable_demo_faucet:
                raise RuntimeError("ENABLE_DEMO_FAUCET=true is forbidden when APP_ENV=prod.")
            if not self.bot_token:
                raise RuntimeError("BOT_TOKEN is required when APP_ENV=prod.")
            if not self.relayer_hmac_secret or len(self.relayer_hmac_secret) < 16:
                raise RuntimeError("RELAYER_HMAC_SECRET (>=16 chars) is required when APP_ENV=prod.")
            if "testnet-pay.crypt.bot" in self.cryptobot_api_url.lower():
                raise RuntimeError("CRYPTOBOT_API_URL must not point to testnet when APP_ENV=prod.")
