from __future__ import annotations

import asyncio
import time
from decimal import Decimal

from .context import BaseContext, MarketType
from .riskgate import RiskRejected
from .strategy_base import BaseStrategy, Signal
from .types import EngineState, PositionState
from .utils_decimal import d
from .utils_ntp import check_ntp_time_sync


class Coordinator:
    """协调器：驱动数据流、策略信号、下单与对账，并保证双腿原子对冲。"""

    def __init__(self, context: BaseContext, strategy: BaseStrategy) -> None:
        self._ctx = context
        self._stg = strategy
        self._running = False

    async def startup(self) -> None:
        await self._ctx.init()
        offset = await check_ntp_time_sync()
        await self._ctx.store.emit({"type": "ntp_check", "offset_s": offset})
        if offset is not None and abs(offset) > 2.0:
            raise RuntimeError("本机时间偏移过大，禁止启动实盘")
        await self._ctx.reconcile()

    async def run(self, *, max_ticks: int | None = None) -> None:
        if self._ctx.state is None:
            raise RuntimeError("Context not initialized")
        self._running = True
        ticks = 0

        while self._running:
            if max_ticks is not None and ticks >= max_ticks:
                break
            ticks += 1

            try:
                spot, perp = await self._ctx.watch_tickers()
            except Exception as e:
                await self._ctx.store.emit({"type": "stream_error", "error": str(e)})
                await asyncio.sleep(1)
                await self._ctx.reconcile()
                continue

            in_pos = self._in_position(self._ctx.state, spot.symbol)
            sig = await self._stg.on_tick(spot=spot, perp=perp, in_position=in_pos)
            await self._ctx.store.emit(
                {
                    "type": "tick",
                    "symbol": spot.symbol,
                    "basis": str(sig.basis),
                    "z": str(sig.z),
                    "action": sig.action,
                }
            )

            await self._update_account_state()

            if sig.action == "enter":
                await self._handle_enter(sig, spot_mid=(spot.bid + spot.ask) / 2, perp_mid=(perp.bid + perp.ask) / 2)
            elif sig.action == "exit":
                await self._handle_exit(sig, spot_mid=(spot.bid + spot.ask) / 2, perp_mid=(perp.bid + perp.ask) / 2)

    def stop(self) -> None:
        self._running = False

    @staticmethod
    def _in_position(state: EngineState, symbol: str) -> bool:
        p = state.positions.get(symbol)
        if p is None:
            return False
        return p.spot_qty != 0 or p.perp_qty != 0

    async def _update_account_state(self) -> None:
        if self._ctx.state is None:
            return
        bal = await self._ctx.fetch_balance()
        try:
            equity = d(bal["equity_usdt"])
            spot_usdt = d(bal["spot"]["USDT"])
            futures_usdt = d(bal["futures"]["USDT"])
            mr = d(bal["futures"]["margin_ratio"]) if bal["futures"].get("margin_ratio") else None
            self._ctx.state.account.margin_ratio = mr
            await self._ctx.update_equity(equity_usdt=equity, spot_usdt=spot_usdt, futures_usdt=futures_usdt)
        except Exception:
            await self._ctx.store.emit({"type": "balance_parse_error", "balance": bal})

    async def _handle_enter(self, sig: Signal, *, spot_mid: Decimal, perp_mid: Decimal) -> None:
        if self._ctx.state is None:
            return
        if self._in_position(self._ctx.state, sig.symbol):
            return

        try:
            await self._ctx.slippage_guard()
        except RiskRejected as e:
            await self._ctx.store.emit({"type": "entry_blocked", "reason": str(e)})
            return

        try:
            await self._atomic_open(symbol=sig.symbol, qty=sig.qty, spot_mid=spot_mid, perp_mid=perp_mid)
        except RiskRejected as e:
            await self._ctx.store.emit({"type": "risk_rejected", "reason": str(e)})
        except Exception as e:
            await self._ctx.store.emit({"type": "entry_error", "error": str(e)})

    async def _handle_exit(self, sig: Signal, *, spot_mid: Decimal, perp_mid: Decimal) -> None:
        if self._ctx.state is None:
            return
        p = self._ctx.state.positions.get(sig.symbol)
        if p is None:
            return
        if p.spot_qty == 0 and p.perp_qty == 0:
            return
        try:
            await self._atomic_close(
                symbol=sig.symbol,
                spot_qty=p.spot_qty,
                perp_qty=p.perp_qty,
                spot_mid=spot_mid,
                perp_mid=perp_mid,
            )
        except Exception as e:
            await self._ctx.store.emit({"type": "exit_error", "error": str(e)})

    async def _atomic_open(self, *, symbol: str, qty: Decimal, spot_mid: Decimal, perp_mid: Decimal) -> None:
        if self._ctx.state is None:
            return
        basis = (perp_mid - spot_mid) / spot_mid if spot_mid != 0 else Decimal("0")

        async def _spot_leg() -> object:
            return await self._ctx.create_order(
                market="spot",
                symbol=symbol,
                side="buy",
                type="market",
                amount=qty,
                price=None,
                est_price=spot_mid,
            )

        async def _perp_leg() -> object:
            return await self._ctx.create_order(
                market="perp",
                symbol=symbol,
                side="sell",
                type="market",
                amount=qty,
                price=None,
                est_price=perp_mid,
            )

        # 双腿并发下单：Spot 买入 + Perp 卖出
        spot_order, perp_order = await asyncio.gather(_spot_leg(), _perp_leg(), return_exceptions=True)

        spot_ok = not isinstance(spot_order, Exception)
        perp_ok = not isinstance(perp_order, Exception)

        if not spot_ok and not perp_ok:
            raise RuntimeError("双腿下单均失败")

        if spot_ok and perp_ok:
            # 不假设成功：必须通过 watch_orders 确认成交状态
            spot_filled = await self._wait_filled(market="spot", symbol=symbol, order_id=spot_order.id)
            perp_filled = await self._wait_filled(market="perp", symbol=symbol, order_id=perp_order.id)
            if spot_filled and perp_filled:
                pos = self._ctx.state.positions.get(symbol) or PositionState(symbol=symbol)
                pos.spot_qty += qty
                pos.perp_qty -= qty
                pos.entry_basis = basis
                pos.entry_ts_ms = int(time.time() * 1000)
                self._ctx.state.positions[symbol] = pos
                await self._ctx.store.emit({"type": "entry_filled", "symbol": symbol, "qty": str(qty)})
                await self._ctx.store.save(self._ctx.state)
                return

            await self._ctx.store.emit({"type": "entry_partial", "symbol": symbol})
            # 若仅成交一腿，立即用市价单回滚另一腿，避免裸露风险
            await self._rollback_partial(
                spot_filled=spot_filled,
                perp_filled=perp_filled,
                symbol=symbol,
                qty=qty,
                spot_mid=spot_mid,
                perp_mid=perp_mid,
            )
            raise RuntimeError("入场出现部分成交，已回滚")

        await self._ctx.store.emit(
            {
                "type": "entry_leg_failed",
                "symbol": symbol,
                "spot_ok": spot_ok,
                "perp_ok": perp_ok,
                "spot_err": str(spot_order) if isinstance(spot_order, Exception) else None,
                "perp_err": str(perp_order) if isinstance(perp_order, Exception) else None,
            }
        )

        if spot_ok:
            await self._ctx.create_order(
                market="spot",
                symbol=symbol,
                side="sell",
                type="market",
                amount=qty,
                price=None,
                est_price=spot_mid,
            )
        if perp_ok:
            await self._ctx.create_order(
                market="perp",
                symbol=symbol,
                side="buy",
                type="market",
                amount=qty,
                price=None,
                est_price=perp_mid,
            )
        raise RuntimeError("单腿失败，已强制对冲回滚")

    async def _atomic_close(
        self, *, symbol: str, spot_qty: Decimal, perp_qty: Decimal, spot_mid: Decimal, perp_mid: Decimal
    ) -> None:
        if self._ctx.state is None:
            return

        close_spot_qty = spot_qty
        close_perp_qty = abs(perp_qty)

        async def _spot_leg() -> object:
            return await self._ctx.create_order(
                market="spot",
                symbol=symbol,
                side="sell",
                type="market",
                amount=close_spot_qty,
                price=None,
                est_price=spot_mid,
            )

        async def _perp_leg() -> object:
            return await self._ctx.create_order(
                market="perp",
                symbol=symbol,
                side="buy",
                type="market",
                amount=close_perp_qty,
                price=None,
                est_price=perp_mid,
            )

        spot_order, perp_order = await asyncio.gather(_spot_leg(), _perp_leg(), return_exceptions=True)
        spot_ok = not isinstance(spot_order, Exception)
        perp_ok = not isinstance(perp_order, Exception)
        if spot_ok and perp_ok:
            spot_filled = await self._wait_filled(market="spot", symbol=symbol, order_id=spot_order.id)
            perp_filled = await self._wait_filled(market="perp", symbol=symbol, order_id=perp_order.id)
            if spot_filled and perp_filled:
                pos = self._ctx.state.positions.get(symbol) or PositionState(symbol=symbol)
                pos.spot_qty = Decimal("0")
                pos.perp_qty = Decimal("0")
                pos.entry_basis = None
                pos.entry_ts_ms = None
                self._ctx.state.positions[symbol] = pos
                await self._ctx.store.emit({"type": "exit_filled", "symbol": symbol})
                await self._ctx.store.save(self._ctx.state)
                return
            await self._rollback_partial(
                spot_filled=spot_filled,
                perp_filled=perp_filled,
                symbol=symbol,
                qty=close_spot_qty,
                spot_mid=spot_mid,
                perp_mid=perp_mid,
            )
            raise RuntimeError("出场部分成交，已回滚")

        await self._ctx.store.emit({"type": "exit_leg_failed", "spot_ok": spot_ok, "perp_ok": perp_ok})
        if spot_ok:
            await self._ctx.create_order(
                market="spot",
                symbol=symbol,
                side="buy",
                type="market",
                amount=close_spot_qty,
                price=None,
                est_price=spot_mid,
            )
        if perp_ok:
            await self._ctx.create_order(
                market="perp",
                symbol=symbol,
                side="sell",
                type="market",
                amount=close_perp_qty,
                price=None,
                est_price=perp_mid,
            )
        raise RuntimeError("出场单腿失败，已强制对冲回滚")

    async def _wait_filled(
        self, *, market: MarketType, symbol: str, order_id: str, timeout_s: float = 5.0
    ) -> bool:
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            orders = await self._ctx.watch_orders(market, symbol)
            for o in orders:
                if o.id == order_id and o.status in ("closed", "filled") and o.filled > 0:
                    return True
            await asyncio.sleep(0.05)
        return False

    async def _rollback_partial(
        self, *, spot_filled: bool, perp_filled: bool, symbol: str, qty: Decimal, spot_mid: Decimal, perp_mid: Decimal
    ) -> None:
        if spot_filled and (not perp_filled):
            await self._ctx.create_order(
                market="spot",
                symbol=symbol,
                side="sell",
                type="market",
                amount=qty,
                price=None,
                est_price=spot_mid,
            )
        if perp_filled and (not spot_filled):
            await self._ctx.create_order(
                market="perp",
                symbol=symbol,
                side="buy",
                type="market",
                amount=qty,
                price=None,
                est_price=perp_mid,
            )
