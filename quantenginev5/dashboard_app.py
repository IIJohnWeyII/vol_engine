from __future__ import annotations

import json
import os
from decimal import Decimal
from typing import Any

import streamlit as st


def _load_json(path: str) -> dict[str, Any] | None:
    if not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _load_jsonl(path: str, limit: int = 2000) -> list[dict[str, Any]]:
    if not os.path.exists(path):
        return []
    rows: list[dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except Exception:
                continue
    return rows[-limit:]


st.set_page_config(page_title="QuantEngineV5 Dashboard", layout="wide")

st.title("QuantEngineV5 实时监控")

state_path = st.sidebar.text_input("state.json 路径", "state.json")
telemetry_path = st.sidebar.text_input("telemetry.jsonl 路径", "telemetry.jsonl")

state = _load_json(state_path) or {}
events = _load_jsonl(telemetry_path)

col1, col2, col3 = st.columns(3)
account = (state.get("account") or {})

with col1:
    st.metric("Equity (USDT)", account.get("equity_usdt", "0"))
with col2:
    st.metric("Spot USDT", account.get("spot_usdt", "0"))
with col3:
    st.metric("Futures USDT", account.get("futures_usdt", "0"))

mr = account.get("margin_ratio")
st.caption(f"Margin Ratio: {mr}")

ticks = [e for e in events if e.get("type") == "tick"]
if ticks:
    basis = [float(Decimal(t.get("basis", "0"))) for t in ticks]
    z = [float(Decimal(t.get("z", "0"))) for t in ticks]
    st.subheader("Basis & Z-Score")
    c1, c2 = st.columns(2)
    with c1:
        st.line_chart(basis, height=240)
    with c2:
        st.line_chart(z, height=240)

st.subheader("最新事件")
st.dataframe(events[-200:][::-1], use_container_width=True)

