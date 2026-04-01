from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal


OrderSide = Literal["buy", "sell"]
OrderType = Literal["market", "limit"]
OrderStatus = Literal["open", "closed", "canceled", "rejected"]


@dataclass(frozen=True)
class Ticker:
    symbol: str
    bid: Decimal
    ask: Decimal
    ts_ms: int


@dataclass(frozen=True)
class OrderBook:
    symbol: str
    bids: list[tuple[Decimal, Decimal]]
    asks: list[tuple[Decimal, Decimal]]
    ts_ms: int


@dataclass
class Order:
    id: str
    symbol: str
    side: OrderSide
    type: OrderType
    amount: Decimal
    price: Decimal | None
    status: OrderStatus = "open"
    filled: Decimal = Decimal("0")
    average: Decimal | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class PositionState:
    symbol: str
    spot_qty: Decimal = Decimal("0")
    perp_qty: Decimal = Decimal("0")
    entry_basis: Decimal | None = None
    entry_ts_ms: int | None = None


@dataclass
class AccountState:
    equity_usdt: Decimal = Decimal("0")
    spot_usdt: Decimal = Decimal("0")
    futures_usdt: Decimal = Decimal("0")
    margin_ratio: Decimal | None = None


@dataclass
class EngineState:
    positions: dict[str, PositionState] = field(default_factory=dict)
    account: AccountState = field(default_factory=AccountState)
    peak_equity_usdt: Decimal = Decimal("0")
    last_reconcile_ts_ms: int | None = None

