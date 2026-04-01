from __future__ import annotations

import asyncio
import time
from collections import deque
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from .config import RiskConfig
from .types import EngineState


class RiskRejected(RuntimeError):
    pass


@dataclass(frozen=True)
class OrderIntent:
    symbol: str
    market: str
    side: str
    type: str
    amount: Decimal
    est_notional_usdt: Decimal


class RiskGate:
    """所有下单统一入口：限制仓位/频率/止损，并触发保证金自平衡。"""

    def __init__(self, cfg: RiskConfig) -> None:
        self._cfg = cfg
        self._order_ts = deque[float]()
        self._last_order_ts: float | None = None

    async def validate_or_raise(self, intent: OrderIntent, state: EngineState, *, now_s: float | None = None) -> None:
        now = time.time() if now_s is None else now_s

        if self._last_order_ts is not None and (now - self._last_order_ts) < self._cfg.min_seconds_between_orders:
            raise RiskRejected("频率过高：触发最小下单间隔")

        cutoff = now - 60.0
        while self._order_ts and self._order_ts[0] < cutoff:
            self._order_ts.popleft()
        if len(self._order_ts) >= self._cfg.max_orders_per_minute:
            raise RiskRejected("频率过高：触发每分钟下单上限")

        if intent.est_notional_usdt > self._cfg.max_position_notional_usdt:
            raise RiskRejected("超出最大名义仓位限制")

        start_equity = state.peak_equity_usdt if state.peak_equity_usdt > 0 else state.account.equity_usdt
        if start_equity > 0:
            peak = state.peak_equity_usdt if state.peak_equity_usdt > 0 else start_equity
            current = state.account.equity_usdt
            drawdown = peak - current
            threshold = min(self._cfg.max_drawdown_usdt, peak * self._cfg.max_drawdown_pct)
            if drawdown >= threshold:
                raise RiskRejected("触发全局止损：超过最大回撤")

    def commit_order(self) -> None:
        now = time.time()
        self._order_ts.append(now)
        self._last_order_ts = now

    async def maybe_rebalance(self, context: "RebalanceCapable", state: EngineState) -> None:
        """保证金率过低则自动划转；具体实现交给 Context。"""
        mr = state.account.margin_ratio
        if mr is None:
            return
        if mr >= self._cfg.min_margin_ratio:
            return
        await context.rebalance_margin(target_ratio=self._cfg.min_margin_ratio)


class RebalanceCapable(Protocol):
    async def rebalance_margin(self, target_ratio: Decimal) -> None:  # pragma: no cover
        ...
