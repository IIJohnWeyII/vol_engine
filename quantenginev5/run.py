from __future__ import annotations

import argparse
import asyncio
import os
from decimal import Decimal

from .config import EngineConfig, RiskConfig
from .context import BacktestContext, LiveContext
from .feed_backtest import BacktestFeed
from .logging_setup import setup_logging
from .coordinator import Coordinator
from .strategy_basis_arb import BasisArbStrategy
from .utils_decimal import configure_decimal, d


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="quantenginev5")
    p.add_argument("--mode", choices=["micro-test", "backtest", "live"], default="micro-test")
    p.add_argument("--data", default="data/sample_basis.csv")
    p.add_argument("--symbol", default="BTC/USDT")
    p.add_argument("--max-ticks", type=int, default=50)
    return p.parse_args()


async def _run() -> None:
    args = _parse_args()
    setup_logging()
    configure_decimal()

    engine_cfg = EngineConfig(symbol=args.symbol)

    if args.mode in ("micro-test", "backtest"):
        start_equity = engine_cfg.micro_test_capital_usdt if args.mode == "micro-test" else Decimal("500")
        feed = BacktestFeed(args.data, start_equity_usdt=start_equity)
        risk_cfg = RiskConfig(max_position_notional_usdt=start_equity)
        ctx = BacktestContext(engine_cfg, risk_cfg, feed)
        stg = BasisArbStrategy(engine_cfg, max_notional_usdt=start_equity)
        coord = Coordinator(ctx, stg)
        await coord.startup()
        await coord.run(max_ticks=args.max_ticks)
        await ctx.close()
        return

    if args.mode == "live":
        exchange_id = os.environ.get("EXCHANGE_ID") or "binance"
        api_key = os.environ.get("API_KEY") or ""
        api_secret = os.environ.get("API_SECRET") or ""
        if not api_key or not api_secret:
            raise RuntimeError("Live 模式需要 EXCHANGE_ID/API_KEY/API_SECRET 环境变量")
        risk_cfg = RiskConfig(max_position_notional_usdt=d(os.environ.get("MAX_NOTIONAL", "20")))
        ctx = LiveContext(engine_cfg, risk_cfg, exchange_id=exchange_id, api_key=api_key, api_secret=api_secret)
        stg = BasisArbStrategy(engine_cfg, max_notional_usdt=risk_cfg.max_position_notional_usdt)
        coord = Coordinator(ctx, stg)
        await coord.startup()
        await coord.run(max_ticks=None)


def main() -> None:
    asyncio.run(_run())


if __name__ == "__main__":
    main()

