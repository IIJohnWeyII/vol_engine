from __future__ import annotations

import asyncio
import json
import os
import time
from dataclasses import asdict, is_dataclass
from decimal import Decimal
from typing import Any

from .types import EngineState, PositionState


def _json_default(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return str(obj)
    if is_dataclass(obj):
        return asdict(obj)
    return str(obj)


def _engine_state_from_dict(payload: dict[str, Any]) -> EngineState:
    positions: dict[str, PositionState] = {}
    for sym, p in (payload.get("positions") or {}).items():
        positions[sym] = PositionState(
            symbol=sym,
            spot_qty=Decimal(str(p.get("spot_qty", "0"))),
            perp_qty=Decimal(str(p.get("perp_qty", "0"))),
            entry_basis=Decimal(str(p["entry_basis"])) if p.get("entry_basis") is not None else None,
            entry_ts_ms=p.get("entry_ts_ms"),
        )
    account = payload.get("account") or {}
    state = EngineState()
    state.positions = positions
    state.account.equity_usdt = Decimal(str(account.get("equity_usdt", "0")))
    state.account.spot_usdt = Decimal(str(account.get("spot_usdt", "0")))
    state.account.futures_usdt = Decimal(str(account.get("futures_usdt", "0")))
    state.account.margin_ratio = (
        Decimal(str(account["margin_ratio"])) if account.get("margin_ratio") is not None else None
    )
    state.peak_equity_usdt = Decimal(str(payload.get("peak_equity_usdt", "0")))
    state.last_reconcile_ts_ms = payload.get("last_reconcile_ts_ms")
    return state


class StateStore:
    """状态持久化：用 JSON 文件保存核心状态，断线重启后用于恢复与对账。"""

    def __init__(self, state_path: str, telemetry_path: str) -> None:
        self._state_path = state_path
        self._telemetry_path = telemetry_path
        self._lock = asyncio.Lock()

    async def load(self) -> EngineState:
        async with self._lock:
            if not os.path.exists(self._state_path):
                return EngineState()
            raw = await asyncio.to_thread(self._read_text, self._state_path)
            payload = json.loads(raw)
            return _engine_state_from_dict(payload)

    async def save(self, state: EngineState) -> None:
        async with self._lock:
            payload = json.dumps(asdict(state), default=_json_default, ensure_ascii=False)
            await asyncio.to_thread(self._atomic_write, self._state_path, payload)

    async def emit(self, event: dict[str, Any]) -> None:
        """写入 JSONL 事件，供面板/排障使用。"""
        record = {"ts_ms": int(time.time() * 1000), **event}
        line = json.dumps(record, default=_json_default, ensure_ascii=False)
        async with self._lock:
            await asyncio.to_thread(self._append_line, self._telemetry_path, line)

    @staticmethod
    def _read_text(path: str) -> str:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()

    @staticmethod
    def _append_line(path: str, line: str) -> None:
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")

    @staticmethod
    def _atomic_write(path: str, text: str) -> None:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)

