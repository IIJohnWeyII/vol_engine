from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class RiskConfig:
    max_position_notional_usdt: Decimal = Decimal("20")
    max_orders_per_minute: int = 30
    min_seconds_between_orders: float = 0.2
    max_drawdown_pct: Decimal = Decimal("0.02")
    max_drawdown_usdt: Decimal = Decimal("10")
    min_margin_ratio: Decimal = Decimal("1.50")


@dataclass(frozen=True)
class EngineConfig:
    symbol: str = "BTC/USDT"
    basis_window_seconds: int = 24 * 60 * 60
    sample_interval_seconds: int = 60
    entry_z: Decimal = Decimal("2.5")
    exit_z: Decimal = Decimal("0.5")
    max_spread_pct: Decimal = Decimal("0.001")
    expected_yield_fee_multiple: Decimal = Decimal("2")
    maker_fee_rate: Decimal = Decimal("0.0002")
    taker_fee_rate: Decimal = Decimal("0.0004")
    state_path: str = "state.json"
    telemetry_path: str = "telemetry.jsonl"
    micro_test_capital_usdt: Decimal = Decimal("5")

