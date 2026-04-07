"""
hyperliquid_client.py - Cliente de execução Hyperliquid Perp.
Consulta book, posição, ordens abertas.
Envia e cancela ordens.
Reconcilia estado real.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Optional

import aiohttp

from src.config import Config

log = logging.getLogger(__name__)

# Índice do ativo no meta da Hyperliquid (precisa resolver via /info)
_ASSET_INDEX_CACHE: dict[str, int] = {}


class HyperliquidClient:
    """
    Interface com a API REST da Hyperliquid.
    Documentação: https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api
    """

    def __init__(self) -> None:
        self.api_url = Config.HL_API_URL
        self.private_key = Config.HL_PRIVATE_KEY
        self.account = Config.HL_ACCOUNT_ADDRESS
        self._session: Optional[aiohttp.ClientSession] = None
        self._asset_index: int = -1
        self._last_book_ts: float = 0.0
        self._best_bid: float = 0.0
        self._best_ask: float = 0.0
        self._sz_decimals: int = 4

    # ─────────────────────────────────────────────────────────────────────────
    # Sessão
    # ─────────────────────────────────────────────────────────────────────────

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=10)
            self._session = aiohttp.ClientSession(timeout=timeout)
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    # ─────────────────────────────────────────────────────────────────────────
    # Bootstrap
    # ─────────────────────────────────────────────────────────────────────────

    async def initialize(self) -> None:
        """Resolve asset index e sz_decimals via /info."""
        idx, sz_dec = await self._resolve_asset(Config.SYMBOL)
        self._asset_index = idx
        self._sz_decimals = sz_dec
        log.info(
            "HL client inicializado | symbol=%s asset_idx=%d sz_decimals=%d",
            Config.SYMBOL, idx, sz_dec,
        )

    async def _resolve_asset(self, symbol: str) -> tuple[int, int]:
        session = await self._get_session()
        payload = {"type": "meta"}
        async with session.post(f"{self.api_url}/info", json=payload) as resp:
            resp.raise_for_status()
            data = await resp.json()

        for i, asset in enumerate(data.get("universe", [])):
            if asset.get("name", "").upper() == symbol.upper():
                sz_dec = int(asset.get("szDecimals", 4))
                log.debug("HL asset resolvido: %s → idx=%d sz_dec=%d", symbol, i, sz_dec)
                return i, sz_dec

        raise ValueError(f"Ativo '{symbol}' não encontrado na Hyperliquid universe.")

    # ─────────────────────────────────────────────────────────────────────────
    # Book / Preço
    # ─────────────────────────────────────────────────────────────────────────

    async def fetch_best_bid_ask(self) -> tuple[float, float]:
        """Retorna (best_bid, best_ask) do L2 snapshot da HL."""
        session = await self._get_session()
        payload = {"type": "l2Book", "coin": Config.SYMBOL}
        async with session.post(f"{self.api_url}/info", json=payload) as resp:
            resp.raise_for_status()
            data = await resp.json()

        levels = data.get("levels", [[], []])
        bids = levels[0]
        asks = levels[1]

        best_bid = float(bids[0]["px"]) if bids else 0.0
        best_ask = float(asks[0]["px"]) if asks else 0.0

        self._best_bid = best_bid
        self._best_ask = best_ask
        self._last_book_ts = time.time()
        return best_bid, best_ask

    def cached_bid_ask(self) -> tuple[float, float]:
        return self._best_bid, self._best_ask

    def book_staleness_ms(self) -> float:
        if self._last_book_ts == 0:
            return float("inf")
        return (time.time() - self._last_book_ts) * 1000

    def is_book_alive(self) -> bool:
        return self.book_staleness_ms() < Config.MAX_STALE_FEED_MS_HL

    # ─────────────────────────────────────────────────────────────────────────
    # Posição
    # ─────────────────────────────────────────────────────────────────────────

    async def fetch_position(self) -> dict:
        """
        Retorna dict com szi (positivo=long, negativo=short), entryPx, etc.
        ou dict vazio se sem posição.
        """
        if not self.account:
            return {}

        session = await self._get_session()
        payload = {"type": "clearinghouseState", "user": self.account}
        async with session.post(f"{self.api_url}/info", json=payload) as resp:
            resp.raise_for_status()
            data = await resp.json()

        symbol = Config.SYMBOL.upper()
        for pos in data.get("assetPositions", []):
            p = pos.get("position", {})
            if p.get("coin", "").upper() == symbol:
                szi = float(p.get("szi", 0))
                if szi != 0:
                    return {
                        "szi": szi,
                        "entry_px": float(p.get("entryPx", 0)),
                        "unrealized_pnl": float(p.get("unrealizedPnl", 0)),
                        "side": "long" if szi > 0 else "short",
                    }
        return {}

    # ─────────────────────────────────────────────────────────────────────────
    # Ordens abertas
    # ─────────────────────────────────────────────────────────────────────────

    async def fetch_open_orders(self) -> list[dict]:
        if not self.account:
            return []

        session = await self._get_session()
        payload = {"type": "openOrders", "user": self.account}
        async with session.post(f"{self.api_url}/info", json=payload) as resp:
            resp.raise_for_status()
            data = await resp.json()

        symbol = Config.SYMBOL.upper()
        return [o for o in data if o.get("coin", "").upper() == symbol]

    # ─────────────────────────────────────────────────────────────────────────
    # Envio de ordens (live only)
    # ─────────────────────────────────────────────────────────────────────────

    async def send_market_order(
        self, side: str, size_contracts: float
    ) -> dict:
        """
        Envia ordem market agressiva (IOC limit com slippage).
        side: "buy" | "sell"
        Retorna resposta da exchange.
        """
        if self._asset_index < 0:
            raise RuntimeError("HL client não inicializado. Chame initialize() antes.")

        is_buy = side.lower() == "buy"
        bid, ask = await self.fetch_best_bid_ask()
        # Limite agressivo: usa ask para compra, bid para venda (com folga de 0.5%)
        if is_buy:
            limit_px = round(ask * 1.005, 2)
        else:
            limit_px = round(bid * 0.995, 2)

        size_str = self._round_size(size_contracts)
        action = {
            "type": "order",
            "orders": [
                {
                    "a": self._asset_index,
                    "b": is_buy,
                    "p": str(limit_px),
                    "s": size_str,
                    "r": False,       # reduce-only = False
                    "t": {"limit": {"tif": "Ioc"}},  # IOC = market-like
                }
            ],
            "grouping": "na",
        }

        response = await self._signed_action(action)
        return response

    async def close_position(self, side: str, size_contracts: float) -> dict:
        """Fecha posição aberta (reduce-only)."""
        is_buy = side.lower() == "buy"
        bid, ask = await self.fetch_best_bid_ask()
        if is_buy:
            limit_px = round(ask * 1.005, 2)
        else:
            limit_px = round(bid * 0.995, 2)

        size_str = self._round_size(abs(size_contracts))
        action = {
            "type": "order",
            "orders": [
                {
                    "a": self._asset_index,
                    "b": is_buy,
                    "p": str(limit_px),
                    "s": size_str,
                    "r": True,        # reduce-only
                    "t": {"limit": {"tif": "Ioc"}},
                }
            ],
            "grouping": "na",
        }
        return await self._signed_action(action)

    async def cancel_order(self, order_id: int) -> dict:
        action = {
            "type": "cancel",
            "cancels": [{"a": self._asset_index, "o": order_id}],
        }
        return await self._signed_action(action)

    # ─────────────────────────────────────────────────────────────────────────
    # Assinatura EIP-712 (Hyperliquid)
    # ─────────────────────────────────────────────────────────────────────────

    async def _signed_action(self, action: dict) -> dict:
        """Assina e posta uma ação na API de exchange da Hyperliquid."""
        try:
            from eth_account import Account
            from eth_account.structured_data.hashing import hash_domain
        except ImportError:
            raise ImportError(
                "eth_account não instalado. Adicione eth-account ao requirements.txt"
            )

        nonce = int(time.time() * 1000)
        phantom_agent = self._build_phantom_agent(action, nonce)
        signature = self._sign_l1_action(phantom_agent)

        payload = {
            "action": action,
            "nonce": nonce,
            "signature": signature,
        }
        if self.account:
            payload["vaultAddress"] = None

        session = await self._get_session()
        async with session.post(
            f"{self.api_url}/exchange", json=payload
        ) as resp:
            data = await resp.json()
            if resp.status != 200:
                log.error("HL order error: status=%d body=%s", resp.status, data)
                raise RuntimeError(f"HL order failed: {data}")
            return data

    def _build_phantom_agent(self, action: dict, nonce: int) -> dict:
        import hashlib, json as _json
        action_bytes = _json.dumps(action, separators=(",", ":")).encode()
        action_hash = hashlib.sha256(action_bytes).hexdigest()
        return {
            "source": "a",     # "a" = arbitrum/hyperliquid mainnet
            "connectionId": action_hash,
        }

    def _sign_l1_action(self, phantom_agent: dict) -> dict:
        from eth_account import Account
        from eth_account.messages import encode_structured_data

        domain = {
            "chainId": 1337,
            "name": "Exchange",
            "verifyingContract": "0x0000000000000000000000000000000000000000",
            "version": "1",
        }
        types = {
            "Agent": [
                {"name": "source", "type": "string"},
                {"name": "connectionId", "type": "bytes32"},
            ]
        }
        import codecs
        conn_id_bytes = codecs.decode(
            phantom_agent["connectionId"].ljust(64, "0"), "hex"
        )

        structured = {
            "types": {
                "EIP712Domain": [
                    {"name": "name", "type": "string"},
                    {"name": "version", "type": "string"},
                    {"name": "chainId", "type": "uint256"},
                    {"name": "verifyingContract", "type": "address"},
                ],
                **types,
            },
            "domain": domain,
            "primaryType": "Agent",
            "message": {
                "source": phantom_agent["source"],
                "connectionId": conn_id_bytes,
            },
        }

        signed = Account.sign_typed_data(self.private_key, full_message=structured)
        return {"r": hex(signed.r), "s": hex(signed.s), "v": signed.v}

    # ─────────────────────────────────────────────────────────────────────────
    # Helpers
    # ─────────────────────────────────────────────────────────────────────────

    def usd_to_contracts(self, usd: float, px: float) -> float:
        if px <= 0:
            return 0.0
        return usd / px

    def _round_size(self, size: float) -> str:
        factor = 10 ** self._sz_decimals
        rounded = int(size * factor) / factor
        return f"{rounded:.{self._sz_decimals}f}"

    def extract_fill_price(self, response: dict) -> float:
        """Extrai preço de fill médio da resposta da exchange."""
        try:
            statuses = response.get("response", {}).get("data", {}).get("statuses", [])
            for s in statuses:
                filled = s.get("filled", {})
                if filled:
                    avg_px = float(filled.get("avgPx", 0))
                    if avg_px > 0:
                        return avg_px
        except Exception:
            pass
        return 0.0

    def extract_order_id(self, response: dict) -> str:
        try:
            statuses = response.get("response", {}).get("data", {}).get("statuses", [])
            for s in statuses:
                resting = s.get("resting", {})
                if resting:
                    return str(resting.get("oid", ""))
                filled = s.get("filled", {})
                if filled:
                    return str(filled.get("oid", ""))
        except Exception:
            pass
        return ""
