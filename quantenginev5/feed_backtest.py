from __future__ import annotations

import asyncio
import csv
import itertools
import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal

from .types import Order, OrderBook, Ticker
from .utils_decimal import d, safe_div


MarketType = Literal["spot", "perp"]


@dataclass
class _Row:
    ts_ms: int
    symbol: str
    spot_bid: Decimal
    spot_ask: Decimal
    perp_bid: Decimal
    perp_ask: Decimal


class BacktestFeed:
    """用历史 CSV 模拟 ccxt.pro 的 watch_* 接口（异步风格）。"""

    def __init__(
        self,
        csv_path: str,
        *,
        start_equity_usdt: Decimal = Decimal("5"),
    ) -> None:
        self._rows = self._load_rows(csv_path)
        self._iter = iter(self._rows)
        self._current: _Row | None = None
        self._closed = False

        self._spot_usdt = start_equity_usdt / 2
        self._futures_usdt = start_equity_usdt - self._spot_usdt
        self._spot_qty = Decimal("0")

        self._perp_qty = Decimal("0")
        self._perp_entry: Decimal | None = None

        self._orders: dict[str, list[Order]] = {"spot": [], "perp": []}
        self._oid = itertools.count(1)

    @staticmethod
    def _load_rows(path: str) -> list[_Row]:
        rows: list[_Row] = []
        with open(path, "r", encoding="utf-8") as f:
            r = csv.DictReader(f)
            for line in r:
                rows.append(
                    _Row(
                        ts_ms=int(line["ts_ms"]),
                        symbol=str(line["symbol"]),
                        spot_bid=d(line["spot_bid"]),
                        spot_ask=d(line["spot_ask"]),
                        perp_bid=d(line["perp_bid"]),
                        perp_ask=d(line["perp_ask"]),
                    )
                )
        if not rows:
            raise ValueError("CSV 无数据")
        return rows

    async def close(self) -> None:
        self._closed = True

    async def watch_tickers(self) -> tuple[Ticker, Ticker]:
        if self._closed:
            raise RuntimeError("feed closed")
        try:
            self._current = next(self._iter)
        except StopIteration:
            raise RuntimeError("回测数据结束")
        row = self._current
        spot = Ticker(symbol=row.symbol, bid=row.spot_bid, ask=row.spot_ask, ts_ms=row.ts_ms)
        perp = Ticker(symbol=row.symbol, bid=row.perp_bid, ask=row.perp_ask, ts_ms=row.ts_ms)
        await asyncio.sleep(0)
        return spot, perp

    async def watch_order_book(self, market: MarketType) -> OrderBook:
        row = self._must_row()
        if market == "spot":
            bid, ask = row.spot_bid, row.spot_ask
        else:
            bid, ask = row.perp_bid, row.perp_ask
        levels = 5
        step = (ask - bid) / Decimal("10") if ask > bid else (bid * Decimal("0.0001"))
        bids = [(bid - step * i, Decimal("1")) for i in range(levels)]
        asks = [(ask + step * i, Decimal("1")) for i in range(levels)]
        await asyncio.sleep(0)
        return OrderBook(symbol=row.symbol, bids=bids, asks=asks, ts_ms=row.ts_ms)

    async def watch_orders(self, market: MarketType, symbol: str) -> list[Order]:
        await asyncio.sleep(0)
        return [o for o in self._orders[market] if o.symbol == symbol]

    async def create_order(
        self,
        *,
        market: MarketType,
        symbol: str,
        side: str,
        type: str,
        amount: Decimal,
        price: Decimal | None,
    ) -> Order:
        row = self._must_row()
        oid = str(next(self._oid))

        if market == "spot":
            bid, ask = row.spot_bid, row.spot_ask
        else:
            bid, ask = row.perp_bid, row.perp_ask

        fill_price: Decimal | None = None
        if type == "market":
            fill_price = ask if side == "buy" else bid
        else:
            if price is None:
                raise ValueError("limit 单必须给 price")
            if side == "buy" and price >= ask:
                fill_price = ask
            if side == "sell" and price <= bid:
                fill_price = bid

        order = Order(
            id=oid,
            symbol=symbol,
            side=side,  # type: ignore
            type=type,  # type: ignore
            amount=amount,
            price=price,
            status="open",
        )

        if fill_price is None:
            order.status = "open"
            order.filled = Decimal("0")
            self._orders[market].append(order)
            await asyncio.sleep(0)
            return order

        order.status = "closed"
        order.filled = amount
        order.average = fill_price
        self._apply_fill(market=market, side=side, amount=amount, price=fill_price)
        self._orders[market].append(order)
        await asyncio.sleep(0)
        return order

    def _apply_fill(self, *, market: MarketType, side: str, amount: Decimal, price: Decimal) -> None:
        if market == "spot":
            if side == "buy":
                cost = amount * price
                if cost > self._spot_usdt:
                    raise RuntimeError("spot 余额不足")
                self._spot_usdt -= cost
                self._spot_qty += amount
            else:
                if amount > self._spot_qty:
                    raise RuntimeError("spot 持仓不足")
                self._spot_qty -= amount
                self._spot_usdt += amount * price
        else:
            if side == "sell":
                new_qty = self._perp_qty - amount
                self._perp_entry = price if self._perp_entry is None else self._perp_entry
                self._perp_qty = new_qty
            else:
                new_qty = self._perp_qty + amount
                self._perp_entry = price if self._perp_entry is None else self._perp_entry
                self._perp_qty = new_qty

    async def fetch_balance(self) -> dict[str, Any]:
        row = self._must_row()
        spot_mid = (row.spot_bid + row.spot_ask) / 2
        perp_mid = (row.perp_bid + row.perp_ask) / 2

        perp_pnl = Decimal("0")
        if self._perp_entry is not None and self._perp_qty != 0:
            perp_pnl = (self._perp_entry - perp_mid) * self._perp_qty

        equity = self._spot_usdt + self._spot_qty * spot_mid + self._futures_usdt + perp_pnl
        mr = self._margin_ratio(perp_mid)

        await asyncio.sleep(0)
        return {
            "equity_usdt": str(equity),
            "spot": {"USDT": str(self._spot_usdt), "asset_qty": str(self._spot_qty)},
            "futures": {
                "USDT": str(self._futures_usdt),
                "perp_qty": str(self._perp_qty),
                "margin_ratio": str(mr),
            },
        }

    async def fetch_open_orders(self) -> list[dict[str, Any]]:
        await asyncio.sleep(0)
        open_orders = []
        for m in ("spot", "perp"):
            for o in self._orders[m]:
                if o.status == "open":
                    open_orders.append({"market": m, "id": o.id, "symbol": o.symbol})
        return open_orders

    async def rebalance_margin(self, target_ratio: Decimal) -> None:
        row = self._must_row()
        perp_mid = (row.perp_bid + row.perp_ask) / 2
        mr = self._margin_ratio(perp_mid)
        if mr >= target_ratio:
            return
        transfer_amt = min(self._spot_usdt, Decimal("1"))
        self._spot_usdt -= transfer_amt
        self._futures_usdt += transfer_amt
        await asyncio.sleep(0)

    def _margin_ratio(self, perp_mid: Decimal) -> Decimal:
        notional = abs(self._perp_qty) * perp_mid
        used = notional * Decimal("0.05")
        if used == 0:
            return Decimal("999")
        return safe_div(self._futures_usdt, used)

    def _must_row(self) -> _Row:
        if self._current is None:
            self._current = self._rows[0]
        return self._current

