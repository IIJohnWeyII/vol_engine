from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from .types import Ticker


ActionType = Literal["enter", "exit", "hold"]


@dataclass(frozen=True)
class Signal:
    action: ActionType
    symbol: str
    qty: Decimal = Decimal("0")
    z: Decimal = Decimal("0")
    basis: Decimal = Decimal("0")
    reason: str = ""


class BaseStrategy:
    """策略只产出信号，不直接调用交易所 SDK。"""

    async def on_tick(self, *, spot: Ticker, perp: Ticker, in_position: bool) -> Signal:  # pragma: no cover
        raise NotImplementedError
