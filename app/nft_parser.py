from __future__ import annotations

import asyncio
import html as html_lib
import logging
import re
import time
from dataclasses import asdict, dataclass
from typing import Any
from urllib.parse import urlparse

import httpx

from app.auth import validate_ton_address
from app.config import Settings
from app.db import COLLECTION_BY_SLUG, COLLECTION_BY_TME_SLUG, Database, SEED_COLLECTIONS, backdrop_hex_pair

logger = logging.getLogger("mrkt.nft_parser")

TME_NFT_REF_RE = re.compile(r"^([A-Za-z][A-Za-z0-9]{2,48})-([1-9][0-9]{0,7})$")
PERCENT_RE = re.compile(r"([0-9]+(?:[.,][0-9]+)?)\s*%")
QUANTITY_RE = re.compile(r"([0-9\s\u00a0,]+)\s*/\s*([0-9\s\u00a0,]+)")
MAX_HTML_BYTES = 512_000


class ParserError(Exception):
    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


@dataclass
class ParsedNft:
    collection_slug: str
    collection_name: str
    tme_slug: str
    gift_number: int
    title: str
    model: str
    model_rarity_bps: int
    backdrop: str
    backdrop_rarity_bps: int
    backdrop_hex_a: str
    backdrop_hex_b: str
    symbol: str
    symbol_rarity_bps: int
    owner_name: str
    onchain_owner: str
    nft_address: str
    image_url: str
    tme_url: str
    issued: int
    supply: int
    source: str
    sale_price_nano: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _camel_to_kebab(slug: str) -> str:
    return re.sub(r"([a-z0-9])([A-Z])", r"\1-\2", slug).lower()


def _parse_percent_bps(text: str, default_bps: int = 200) -> int:
    m = PERCENT_RE.search(text or "")
    if not m:
        return default_bps
    raw = m.group(1).replace(",", ".")
    parts = raw.split(".", 1)
    whole = int(parts[0])
    frac = int((parts[1] if len(parts) > 1 else "").ljust(2, "0")[:2])
    bps = whole * 100 + frac
    return max(1, min(10_000, bps))


def _strip_tags(raw: str) -> str:
    return html_lib.unescape(re.sub(r"<[^>]+>", " ", raw or "")).strip()


def _clean_int(raw: str) -> int:
    digits = re.sub(r"[^0-9]", "", raw or "")
    return int(digits) if digits else 0


def _is_safe_artwork_url(url: str) -> bool:
    if not url:
        return False
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.username or parsed.password:
        return False
    host = (parsed.hostname or "").lower()
    return (
        host.endswith(".telesco.pe")
        or host == "cache.tonkeeper.com"
        or host == "t.me"
    )


def parse_tme_nft_ref(raw_input: str) -> tuple[str, int]:
    """Strict allowlist parser for t.me/nft/<Slug>-<Number> (prevents SSRF)."""
    cleaned = (raw_input or "").strip()
    if not cleaned:
        raise ParserError("Provide a t.me/nft/Slug-Number link or gift code.", 400)
    if any(ch in cleaned for ch in ("@", "\\", "\r", "\n", "\t", " ")):
        raise ParserError("Invalid t.me/nft link format.", 400)

    ref = cleaned
    if "://" in cleaned or cleaned.lower().startswith("t.me/"):
        candidate = cleaned if "://" in cleaned else f"https://{cleaned}"
        parsed = urlparse(candidate)
        if parsed.scheme != "https" or (parsed.hostname or "").lower() != "t.me":
            raise ParserError("Only https://t.me/nft/... links are allowed.", 400)
        if parsed.port is not None or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ParserError("Invalid t.me/nft URL components.", 400)
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) != 2 or parts[0].lower() != "nft":
            raise ParserError("URL path must be /nft/<Collection>-<Number>.", 400)
        ref = parts[1]

    m = TME_NFT_REF_RE.fullmatch(ref)
    if not m:
        raise ParserError("Expected format like PlushPepe-1 or https://t.me/nft/PlushPepe-1.", 400)
    return m.group(1), int(m.group(2))


def parse_tme_nft_html(raw_html: str, tme_slug: str, gift_number: int) -> ParsedNft:
    og_title_m = re.search(r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']*)["\']', raw_html)
    og_img_m = re.search(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']*)["\']', raw_html)
    title = html_lib.unescape(og_title_m.group(1)).strip() if og_title_m else ""
    img_url = html_lib.unescape(og_img_m.group(1)).strip() if og_img_m else ""
    if not _is_safe_artwork_url(img_url):
        img_url = ""

    rows: dict[str, str] = {}
    for k_raw, v_raw in re.findall(r"<th[^>]*>(.*?)</th>\s*<td[^>]*>(.*?)</td>", raw_html, re.S | re.I):
        key = _strip_tags(k_raw).lower()
        val = re.sub(r"\s+", " ", _strip_tags(v_raw)).strip()
        if key:
            rows[key] = val

    if not rows.get("model") and not rows.get("backdrop"):
        raise ParserError(f"Gift {tme_slug}-{gift_number} was not found on t.me/nft.", 404)

    def split_trait(val: str, default_name: str) -> tuple[str, int]:
        if not val:
            return default_name, 200
        bps = _parse_percent_bps(val, 200)
        name = PERCENT_RE.sub("", val).strip(" -·\u00a0")
        return name or default_name, bps

    model, model_bps = split_trait(rows.get("model", ""), "Original")
    backdrop, bd_bps = split_trait(rows.get("backdrop", ""), "Onyx Black")
    symbol, sym_bps = split_trait(rows.get("symbol", ""), "Star")

    qty_match = QUANTITY_RE.search(rows.get("quantity", ""))
    issued = _clean_int(qty_match.group(1)) if qty_match else 0
    supply = _clean_int(qty_match.group(2)) if qty_match else 0

    stop_colors = re.findall(r'stop-color=["\'](#[0-9a-fA-F]{6})["\']', raw_html)
    _bd_name, def_a, def_b, _def_bps = backdrop_hex_pair(backdrop)
    hex_a = stop_colors[0] if len(stop_colors) >= 1 else def_a
    hex_b = stop_colors[1] if len(stop_colors) >= 2 else def_b

    known = COLLECTION_BY_TME_SLUG.get(tme_slug.lower())
    if known:
        coll_slug, coll_name = known[0], known[1]
        canonical_tme = known[5]
    else:
        coll_slug = _camel_to_kebab(tme_slug)
        coll_name = title.split("#")[0].strip() if "#" in title else re.sub(r"([a-z])([A-Z])", r"\1 \2", tme_slug)
        canonical_tme = tme_slug

    return ParsedNft(
        collection_slug=coll_slug,
        collection_name=coll_name,
        tme_slug=canonical_tme,
        gift_number=gift_number,
        title=title or f"{coll_name} #{gift_number}",
        model=model,
        model_rarity_bps=model_bps,
        backdrop=backdrop,
        backdrop_rarity_bps=bd_bps,
        backdrop_hex_a=hex_a,
        backdrop_hex_b=hex_b,
        symbol=symbol,
        symbol_rarity_bps=sym_bps,
        owner_name=rows.get("owner", ""),
        onchain_owner="",
        nft_address="",
        image_url=img_url,
        tme_url=f"https://t.me/nft/{canonical_tme}-{gift_number}",
        issued=issued,
        supply=supply,
        source="tme",
    )


async def fetch_tme_nft(raw_input: str, client: httpx.AsyncClient) -> ParsedNft:
    tme_slug, gift_number = parse_tme_nft_ref(raw_input)
    url = f"https://t.me/nft/{tme_slug}-{gift_number}"
    try:
        resp = await client.get(
            url,
            headers={"User-Agent": "MRKT-Marketplace/2.0"},
            follow_redirects=False,
        )
    except httpx.HTTPError as exc:
        raise ParserError(f"Failed to reach t.me/nft ({type(exc).__name__}).", 502) from exc

    if resp.status_code in {301, 302, 303, 307, 308}:
        raise ParserError(f"Gift {tme_slug}-{gift_number} does not exist (redirected).", 404)
    if resp.status_code != 200:
        raise ParserError(f"t.me/nft returned HTTP {resp.status_code}.", 502)
    body = resp.content[:MAX_HTML_BYTES].decode("utf-8", errors="ignore")
    return parse_tme_nft_html(body, tme_slug, gift_number)


def _extract_gift_number(name: str, fallback_index: int) -> int:
    m = re.search(r"#([0-9]+)", name or "")
    if m:
        return int(m.group(1))
    return max(1, fallback_index)


def _best_tonkeeper_preview(previews: list[dict[str, Any]]) -> str:
    preferred = ("500x500", "1500x1500", "100x100")
    by_res = {str(p.get("resolution") or ""): str(p.get("url") or "") for p in previews or []}
    for key in preferred:
        url = by_res.get(key, "")
        if url and _is_safe_artwork_url(url):
            return url
    return ""


def parse_tonapi_nft_item(item: dict[str, Any], collection_slug: str, tme_slug: str) -> ParsedNft | None:
    meta = item.get("metadata") or {}
    name = str(meta.get("name") or "").strip()
    if not name:
        return None
    gift_num = _extract_gift_number(name, int(item.get("index") or 0) % 100_000)
    attrs = {str(a.get("trait_type") or "").lower(): str(a.get("value") or "").strip() for a in meta.get("attributes") or []}
    model = attrs.get("model") or "Original"
    backdrop = attrs.get("backdrop") or "Onyx Black"
    symbol = attrs.get("symbol") or "Star"
    _bd_name, hex_a, hex_b, bd_bps = backdrop_hex_pair(backdrop)
    img_url = _best_tonkeeper_preview(item.get("previews") or [])
    owner_obj = item.get("owner") or {}
    onchain_owner = str(owner_obj.get("address") or "")
    nft_address = str(item.get("address") or "")
    known = COLLECTION_BY_SLUG.get(collection_slug)
    coll_name = known[1] if known else str((item.get("collection") or {}).get("name") or collection_slug)

    sale_price_nano = 0
    sale_obj = item.get("sale")
    if isinstance(sale_obj, dict):
        price_obj = sale_obj.get("price") or {}
        if str(price_obj.get("token_name") or "TON").upper() == "TON":
            try:
                sale_price_nano = int(price_obj.get("value") or 0)
            except (TypeError, ValueError):
                sale_price_nano = 0

    return ParsedNft(
        collection_slug=collection_slug,
        collection_name=coll_name,
        tme_slug=tme_slug,
        gift_number=gift_num,
        title=name,
        model=model,
        model_rarity_bps=180,
        backdrop=backdrop,
        backdrop_rarity_bps=bd_bps,
        backdrop_hex_a=hex_a,
        backdrop_hex_b=hex_b,
        symbol=symbol,
        symbol_rarity_bps=150,
        owner_name=str(owner_obj.get("name") or ""),
        onchain_owner=onchain_owner,
        nft_address=nft_address,
        image_url=img_url,
        tme_url=f"https://t.me/nft/{tme_slug}-{gift_num}",
        issued=0,
        supply=known[3] if known else 0,
        source="tonapi",
        sale_price_nano=sale_price_nano,
    )


def _tonapi_headers(settings: Settings) -> dict[str, str]:
    headers = {"User-Agent": "MRKT-Marketplace/2.0"}
    if settings.tonapi_key:
        headers["Authorization"] = f"Bearer {settings.tonapi_key}"
    return headers


async def fetch_tonapi_collection_items(
    collection_slug: str,
    contract_address: str,
    tme_slug: str,
    settings: Settings,
    client: httpx.AsyncClient,
    limit: int = 12,
) -> list[ParsedNft]:
    if not validate_ton_address(contract_address):
        raise ParserError("Invalid collection contract address.", 400)
    safe_limit = max(1, min(30, limit))
    url = f"{settings.tonapi_url}/v2/nfts/collections/{contract_address}/items?limit={safe_limit}"
    try:
        resp = await client.get(url, headers=_tonapi_headers(settings), follow_redirects=False)
    except httpx.HTTPError as exc:
        raise ParserError(f"TonAPI unavailable ({type(exc).__name__}).", 502) from exc
    if resp.status_code != 200:
        raise ParserError(f"TonAPI returned HTTP {resp.status_code}.", 502)
    payload = resp.json()
    out: list[ParsedNft] = []
    for raw in payload.get("nft_items") or []:
        parsed = parse_tonapi_nft_item(raw, collection_slug, tme_slug)
        if parsed:
            out.append(parsed)
    return out


async def fetch_tonapi_wallet_nfts(
    wallet_address: str,
    settings: Settings,
    client: httpx.AsyncClient,
    limit: int = 30,
) -> list[dict[str, Any]]:
    addr = (wallet_address or "").strip()
    if not validate_ton_address(addr):
        raise ParserError("Invalid TON wallet address.", 400)
    safe_limit = max(1, min(50, limit))
    url = f"{settings.tonapi_url}/v2/accounts/{addr}/nfts?limit={safe_limit}"
    try:
        resp = await client.get(url, headers=_tonapi_headers(settings), follow_redirects=False)
    except httpx.HTTPError as exc:
        raise ParserError(f"TonAPI unavailable ({type(exc).__name__}).", 502) from exc
    if resp.status_code == 404:
        return []
    if resp.status_code != 200:
        raise ParserError(f"TonAPI returned HTTP {resp.status_code}.", 502)

    known_by_name = {row[1].lower(): row for row in SEED_COLLECTIONS}
    results: list[dict[str, Any]] = []
    for item in resp.json().get("nft_items") or []:
        meta = item.get("metadata") or {}
        coll = item.get("collection") or {}
        coll_name = str(coll.get("name") or "").strip()
        img_url = _best_tonkeeper_preview(item.get("previews") or [])
        nft_addr = str(item.get("address") or "")
        attrs = [
            {"trait_type": str(a.get("trait_type") or ""), "value": str(a.get("value") or "")}
            for a in (meta.get("attributes") or [])[:5]
        ]
        matched_tme = ""
        low_coll = coll_name.lower()
        for row in SEED_COLLECTIONS:
            if row[1].lower() in low_coll or row[5].lower() in low_coll.replace(" ", "").replace("'", "").replace("’", ""):
                matched_tme = row[5]
                break
        name = str(meta.get("name") or "Unnamed NFT")
        gift_num = _extract_gift_number(name, 0)
        results.append({
            "name": name,
            "collection_name": coll_name or "TON NFT",
            "nft_address": nft_addr,
            "image_url": img_url,
            "verified": bool(item.get("verified", False)),
            "is_telegram_gift": bool(matched_tme),
            "tme_url": f"https://t.me/nft/{matched_tme}-{gift_num}" if matched_tme and gift_num > 0 else "",
            "tonviewer_url": f"https://tonviewer.com/{nft_addr}" if nft_addr else "",
            "attributes": attrs,
        })
    return results


class RateCache:
    """Caches live TON/USD exchange rate in integer micro-USD (never returns fake 1.0)."""

    def __init__(self, ttl_sec: int = 60) -> None:
        self.ttl_sec = ttl_sec
        self._lock = asyncio.Lock()
        self._usd_micro: int | None = None
        self._diff_24h: str = ""
        self._updated_at: int = 0

    async def get_ton_usd(self, settings: Settings, client: httpx.AsyncClient | None = None) -> dict[str, Any]:
        now = int(time.time())
        if self._usd_micro is not None and (now - self._updated_at) < self.ttl_sec:
            return self._payload()

        async with self._lock:
            now = int(time.time())
            if self._usd_micro is not None and (now - self._updated_at) < self.ttl_sec:
                return self._payload()
            url = f"{settings.tonapi_url}/v2/rates?tokens=ton&currencies=usd"
            try:
                if client is not None:
                    resp = await client.get(url, headers=_tonapi_headers(settings), follow_redirects=False)
                else:
                    timeout = httpx.Timeout(connect=4.0, read=6.0, write=4.0, pool=4.0)
                    async with httpx.AsyncClient(timeout=timeout) as temp_client:
                        resp = await temp_client.get(url, headers=_tonapi_headers(settings), follow_redirects=False)
                resp.raise_for_status()
                ton_info = ((resp.json().get("rates") or {}).get("TON") or {})
                price_raw = (ton_info.get("prices") or {}).get("USD")
                if price_raw is not None:
                    usd_micro = int(round(float(price_raw) * 1_000_000))
                    if 1_000 <= usd_micro <= 1_000_000_000:
                        self._usd_micro = usd_micro
                        self._diff_24h = str((ton_info.get("diff_24h") or {}).get("USD") or "")
                        self._updated_at = now
            except Exception as exc:
                logger.warning("Failed to refresh TON/USD rate: %s", type(exc).__name__)
            return self._payload()

    def _payload(self) -> dict[str, Any]:
        if self._usd_micro is None:
            return {"available": False, "usd_micro_per_ton": None, "usd_display": None, "diff_24h": "", "updated_at": 0}
        return {
            "available": True,
            "usd_micro_per_ton": self._usd_micro,
            "usd_display": f"{self._usd_micro / 1_000_000:.2f}",
            "diff_24h": self._diff_24h,
            "updated_at": self._updated_at,
        }


async def sync_live_catalog_startup(db: Database, settings: Settings, rate_cache: RateCache) -> None:
    """Best-effort startup enrichment: pulls real 500x500 HD Telegram NFT art & live TON/USD rate."""
    if not settings.enable_live_sync:
        return
    timeout = httpx.Timeout(connect=5.0, read=10.0, write=5.0, pool=5.0)
    sem = asyncio.Semaphore(2)
    async with httpx.AsyncClient(timeout=timeout) as client:
        await rate_cache.get_ton_usd(settings, client)

        async def _sync_one(slug: str, _name: str, _icon: str, _supply: int, _order: int, tme_slug: str, contract: str) -> None:
            if not contract:
                return
            async with sem:
                for attempt in range(2):
                    try:
                        items = await fetch_tonapi_collection_items(slug, contract, tme_slug, settings, client, limit=5)
                        if items:
                            updated = await db.enrich_collection_artwork(slug, [i.to_dict() for i in items])
                            logger.info("Synced live HD artwork collection=%s updated=%d", slug, updated)
                            break
                    except Exception as exc:
                        if attempt == 0:
                            await asyncio.sleep(1.2)
                        else:
                            logger.warning("Startup sync skipped collection=%s err=%s", slug, type(exc).__name__)
                await asyncio.sleep(0.35)

        await asyncio.gather(*[_sync_one(*row) for row in SEED_COLLECTIONS])
