from __future__ import annotations

import asyncio
import importlib
import time
from decimal import Decimal
from typing import Any, Literal, TYPE_CHECKING

from loguru import logger

from .config import EngineConfig, RiskConfig
from .persistence import StateStore
from .riskgate import OrderIntent, RiskGate, RiskRejected
from .types import EngineState, Order, OrderBook, Ticker
from .utils_decimal import d, safe_div

if TYPE_CHECKING:
    from .feed_backtest import BacktestFeed


MarketType = Literal["spot", "perp"]


class BaseContext:
    """策略层唯一依赖入口：数据、下单、对账都通过 Context。"""

    def __init__(self, engine_cfg: EngineConfig, risk_cfg: RiskConfig) -> None:
        self.engine_cfg = engine_cfg
        self.risk_cfg = risk_cfg
        self.store = StateStore(engine_cfg.state_path, engine_cfg.telemetry_path)
        self.state: EngineState | None = None
        self._risk = RiskGate(risk_cfg)

    async def init(self) -> None:
        self.state = await self.store.load()
        if self.state.account.equity_usdt > self.state.peak_equity_usdt:
            self.state.peak_equity_usdt = self.state.account.equity_usdt

    async def close(self) -> None:  # pragma: no cover
        raise NotImplementedError

    async def watch_tickers(self) -> tuple[Ticker, Ticker]:  # pragma: no cover
        raise NotImplementedError

    async def watch_order_book(self, market: MarketType) -> OrderBook:  # pragma: no cover
        raise NotImplementedError

    async def watch_orders(self, market: MarketType, symbol: str) -> list[Order]:  # pragma: no cover
        raise NotImplementedError

    async def fetch_balance(self) -> dict[str, Any]:  # pragma: no cover
        raise NotImplementedError

    async def fetch_open_orders(self) -> list[dict[str, Any]]:  # pragma: no cover
        raise NotImplementedError

    async def rebalance_margin(self, target_ratio: Decimal) -> None:
        await self.store.emit({"type": "margin_rebalance_skip", "target_ratio": str(target_ratio)})

    async def reconcile(self) -> None:
        """重连/周期性对账：用交易所真实状态纠正本地逻辑位移。"""
        if self.state is None:
            raise RuntimeError("Context not initialized")
        bal = await self.fetch_balance()
        open_orders = await self.fetch_open_orders()
        await self.store.emit({"type": "reconcile", "balance": bal, "open_orders": open_orders})
        self.state.last_reconcile_ts_ms = int(time.time() * 1000)
        await self.store.save(self.state)

    async def create_order(
        self,
        *,
        market: MarketType,
        symbol: str,
        side: Literal["buy", "sell"],
        type: Literal["market", "limit"],
        amount: Decimal,
        price: Decimal | None,
        est_price: Decimal,
    ) -> Order:
        if self.state is None:
            raise RuntimeError("Context not initialized")
        intent = OrderIntent(
            symbol=symbol,
            market=market,
            side=side,
            type=type,
            amount=amount,
            est_notional_usdt=amount * est_price,
        )
        await self._risk.maybe_rebalance(self, self.state)
        await self._risk.validate_or_raise(intent, self.state)

        try:
            order = await self._create_order_raw(
                market=market, symbol=symbol, side=side, type=type, amount=amount, price=price
            )
        except Exception as e:
            await self.store.emit({"type": "order_error", "market": market, "error": str(e)})
            raise
        else:
            self._risk.commit_order()
            await self.store.emit({"type": "order_sent", "market": market, "order": order})
            return order

    async def _create_order_raw(
        self,
        *,
        market: MarketType,
        symbol: str,
        side: Literal["buy", "sell"],
        type: Literal["market", "limit"],
        amount: Decimal,
        price: Decimal | None,
    ) -> Order:  # pragma: no cover
        raise NotImplementedError

    async def slippage_guard(self) -> None:
        """检查前 5 档盘口，如果买卖价差过大则禁止开仓。"""
        spot = await self.watch_order_book("spot")
        perp = await self.watch_order_book("perp")

        def _spread_pct(book: OrderBook) -> Decimal:
            if len(book.bids) < 5 or len(book.asks) < 5:
                return Decimal("1")
            bid = book.bids[0][0]
            ask = book.asks[0][0]
            mid = (bid + ask) / 2
            return safe_div(ask - bid, mid)

        spot_spread = _spread_pct(spot)
        perp_spread = _spread_pct(perp)
        if spot_spread > self.engine_cfg.max_spread_pct or perp_spread > self.engine_cfg.max_spread_pct:
            raise RiskRejected("滑点保护：盘口价差过大")

    async def update_equity(self, equity_usdt: Decimal, *, spot_usdt: Decimal, futures_usdt: Decimal) -> None:
        if self.state is None:
            raise RuntimeError("Context not initialized")
        self.state.account.equity_usdt = equity_usdt
        self.state.account.spot_usdt = spot_usdt
        self.state.account.futures_usdt = futures_usdt
        if equity_usdt > self.state.peak_equity_usdt:
            self.state.peak_equity_usdt = equity_usdt
        await self.store.save(self.state)


class BacktestContext(BaseContext):
    def __init__(self, engine_cfg: EngineConfig, risk_cfg: RiskConfig, feed: "BacktestFeed") -> None:
        super().__init__(engine_cfg, risk_cfg)
        self._feed = feed

    async def close(self) -> None:
        await self._feed.close()

    async def watch_tickers(self) -> tuple[Ticker, Ticker]:
        return await self._feed.watch_tickers()

    async def watch_order_book(self, market: MarketType) -> OrderBook:
        return await self._feed.watch_order_book(market)

    async def watch_orders(self, market: MarketType, symbol: str) -> list[Order]:
        return await self._feed.watch_orders(market, symbol)

    async def fetch_balance(self) -> dict[str, Any]:
        return await self._feed.fetch_balance()

    async def fetch_open_orders(self) -> list[dict[str, Any]]:
        return await self._feed.fetch_open_orders()

    async def rebalance_margin(self, target_ratio: Decimal) -> None:
        await self._feed.rebalance_margin(target_ratio)
        await self.store.emit({"type": "margin_rebalance", "target_ratio": str(target_ratio)})

    async def _create_order_raw(
        self,
        *,
        market: MarketType,
        symbol: str,
        side: Literal["buy", "sell"],
        type: Literal["market", "limit"],
        amount: Decimal,
        price: Decimal | None,
    ) -> Order:
        return await self._feed.create_order(
            market=market, symbol=symbol, side=side, type=type, amount=amount, price=price
        )


class LiveContext(BaseContext):
    """ccxt.pro 实盘 Context：延迟导入，保证回测模式无依赖也能运行。"""

    def __init__(
        self,
        engine_cfg: EngineConfig,
        risk_cfg: RiskConfig,
        *,
        exchange_id: str,
        api_key: str,
        api_secret: str,
        spot_options: dict[str, Any] | None = None,
        perp_options: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(engine_cfg, risk_cfg)
        self._exchange_id = exchange_id
        self._api_key = api_key
        self._api_secret = api_secret
        self._spot_options = spot_options or {}
        self._perp_options = perp_options or {}
        self._spot = None
        self._perp = None

    async def init(self) -> None:
        await super().init()
        ccxtpro = importlib.import_module("ccxt.pro")
        cls = getattr(ccxtpro, self._exchange_id)
        self._spot = cls({"apiKey": self._api_key, "secret": self._api_secret, **self._spot_options})
        self._perp = cls({"apiKey": self._api_key, "secret": self._api_secret, **self._perp_options})
        await self.store.emit({"type": "live_init", "exchange": self._exchange_id})

    async def close(self) -> None:
        if self._spot is not None:
            await self._spot.close()
        if self._perp is not None:
            await self._perp.close()

    async def watch_tickers(self) -> tuple[Ticker, Ticker]:
        if self._spot is None or self._perp is None:
            raise RuntimeError("LiveContext not initialized")
        spot_raw, perp_raw = await asyncio.gather(
            self._spot.watch_ticker(self.engine_cfg.symbol),
            self._perp.watch_ticker(self.engine_cfg.symbol),
        )
        spot = Ticker(
            symbol=self.engine_cfg.symbol,
            bid=d(spot_raw["bid"]),
            ask=d(spot_raw["ask"]),
            ts_ms=int(spot_raw.get("timestamp") or time.time() * 1000),
        )
        perp = Ticker(
            symbol=self.engine_cfg.symbol,
            bid=d(perp_raw["bid"]),
            ask=d(perp_raw["ask"]),
            ts_ms=int(perp_raw.get("timestamp") or time.time() * 1000),
        )
        return spot, perp

    async def watch_order_book(self, market: MarketType) -> OrderBook:
        if self._spot is None or self._perp is None:
            raise RuntimeError("LiveContext not initialized")
        ex = self._spot if market == "spot" else self._perp
        raw = await ex.watch_order_book(self.engine_cfg.symbol)
        bids = [(d(p), d(a)) for p, a in (raw.get("bids") or [])]
        asks = [(d(p), d(a)) for p, a in (raw.get("asks") or [])]
        return OrderBook(
            symbol=self.engine_cfg.symbol,
            bids=bids,
            asks=asks,
            ts_ms=int(raw.get("timestamp") or time.time() * 1000),
        )

    async def watch_orders(self, market: MarketType, symbol: str) -> list[Order]:
        if self._spot is None or self._perp is None:
            raise RuntimeError("LiveContext not initialized")
        ex = self._spot if market == "spot" else self._perp
        raw_list = await ex.watch_orders(symbol)
        orders: list[Order] = []
        for r in raw_list:
            orders.append(
                Order(
                    id=str(r.get("id")),
                    symbol=str(r.get("symbol")),
                    side=str(r.get("side")),
                    type=str(r.get("type")),
                    amount=d(r.get("amount") or 0),
                    price=d(r["price"]) if r.get("price") is not None else None,
                    status=str(r.get("status") or "open"),
                    filled=d(r.get("filled") or 0),
                    average=d(r["average"]) if r.get("average") is not None else None,
                    raw=r,
                )
            )
        return orders

    async def fetch_balance(self) -> dict[str, Any]:
        if self._spot is None or self._perp is None:
            raise RuntimeError("LiveContext not initialized")
        spot_bal, perp_bal = await asyncio.gather(self._spot.fetch_balance(), self._perp.fetch_balance())

        def _pick_usdt(bal: dict[str, Any]) -> Decimal:
            free = (bal.get("free") or {}).get("USDT")
            total = (bal.get("total") or {}).get("USDT")
            return d(free) if free is not None else d(total or 0)

        spot_usdt = _pick_usdt(spot_bal)
        futures_usdt = _pick_usdt(perp_bal)
        equity = spot_usdt + futures_usdt

        mr = None
        info = perp_bal.get("info") or {}
        for k in ("marginRatio", "margin_ratio", "marginRate"):
            if info.get(k) is not None:
                try:
                    mr = d(info[k])
                except Exception:
                    mr = None
                break

        return {
            "equity_usdt": str(equity),
            "spot": {"USDT": str(spot_usdt), "raw": spot_bal},
            "futures": {"USDT": str(futures_usdt), "margin_ratio": str(mr) if mr is not None else None, "raw": perp_bal},
        }

    async def fetch_open_orders(self) -> list[dict[str, Any]]:
        if self._spot is None or self._perp is None:
            raise RuntimeError("LiveContext not initialized")
        spot_open, perp_open = await asyncio.gather(
            self._spot.fetch_open_orders(self.engine_cfg.symbol),
            self._perp.fetch_open_orders(self.engine_cfg.symbol),
        )
        return [{"spot": spot_open}, {"perp": perp_open}]

    async def rebalance_margin(self, target_ratio: Decimal) -> None:
        if self._spot is None or self._perp is None:
            return
        try:
            await self._spot.transfer(code="USDT", amount=1, fromAccount="spot", toAccount="future")
            await self.store.emit({"type": "margin_rebalance", "target_ratio": str(target_ratio), "ok": True})
        except Exception as e:
            logger.bind(err=str(e)).warning("margin rebalance failed")
            await self.store.emit({"type": "margin_rebalance", "target_ratio": str(target_ratio), "ok": False})

    async def _create_order_raw(
        self,
        *,
        market: MarketType,
        symbol: str,
        side: Literal["buy", "sell"],
        type: Literal["market", "limit"],
        amount: Decimal,
        price: Decimal | None,
    ) -> Order:
        if self._spot is None or self._perp is None:
            raise RuntimeError("LiveContext not initialized")
        ex = self._spot if market == "spot" else self._perp
        raw = await ex.create_order(
            symbol,
            type,
            side,
            float(str(amount)),
            float(str(price)) if price is not None else None,
        )
        return Order(
            id=str(raw.get("id")),
            symbol=symbol,
            side=side,
            type=type,
            amount=amount,
            price=price,
            status=str(raw.get("status") or "open"),
            filled=d(raw.get("filled") or 0),
            average=d(raw["average"]) if raw.get("average") is not None else None,
            raw=raw,
        )
