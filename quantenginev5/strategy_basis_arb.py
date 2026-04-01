from __future__ import annotations

import asyncio
from collections import deque
from decimal import Decimal

from .config import EngineConfig
from .strategy_base import BaseStrategy, Signal
from .types import Ticker
from .utils_decimal import safe_div


def _mean_std(values: list[Decimal]) -> tuple[Decimal, Decimal]:
    n = len(values)
    if n == 0:
        return Decimal("0"), Decimal("0")
    s = sum(values)
    mean = s / Decimal(n)
    if n < 2:
        return mean, Decimal("0")
    var = sum((x - mean) * (x - mean) for x in values) / Decimal(n - 1)
    std = var.sqrt() if var > 0 else Decimal("0")
    return mean, std


class BasisArbStrategy(BaseStrategy):
    """24h 滚动基差 Z-Score 策略：入场 Z>2.5，出场 Z<0.5。"""

    def __init__(self, cfg: EngineConfig, *, max_notional_usdt: Decimal) -> None:
        self._cfg = cfg
        self._max_notional = max_notional_usdt
        self._basis: deque[tuple[int, Decimal]] = deque()

    async def on_tick(self, *, spot: Ticker, perp: Ticker, in_position: bool) -> Signal:
        spot_mid = (spot.bid + spot.ask) / 2
        perp_mid = (perp.bid + perp.ask) / 2
        basis = safe_div(perp_mid - spot_mid, spot_mid)

        self._basis.append((spot.ts_ms, basis))
        cutoff_ms = spot.ts_ms - self._cfg.basis_window_seconds * 1000
        while self._basis and self._basis[0][0] < cutoff_ms:
            self._basis.popleft()

        values = [b for _, b in self._basis]
        mean, std = await asyncio.to_thread(_mean_std, values)
        z = safe_div(basis - mean, std) if std != 0 else Decimal("0")

        fee_total = self._cfg.taker_fee_rate * Decimal("4")
        expected_yield = basis
        if (not in_position) and z > self._cfg.entry_z and expected_yield > fee_total * self._cfg.expected_yield_fee_multiple:
            qty = safe_div(self._max_notional, spot_mid)
            return Signal(
                action="enter",
                symbol=spot.symbol,
                qty=qty,
                z=z,
                basis=basis,
                reason="entry_z_and_yield",
            )
        if in_position and z < self._cfg.exit_z:
            return Signal(action="exit", symbol=spot.symbol, qty=Decimal("0"), z=z, basis=basis, reason="exit_z")

        return Signal(action="hold", symbol=spot.symbol, z=z, basis=basis, reason="hold")
