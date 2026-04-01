# QuantEngineV5

高性能 Spot-Perp Basis Arbitrage（现货-永续基差套利）框架，支持“零修改”切换回测/实盘：策略层只依赖 `Context`，不直接调用交易所 SDK。

## 策略

- 基差：`Basis = (Perp - Spot) / Spot`
- 24h 滚动 Z-Score
- 入场：`Z > 2.5` 且预期收益 > 2x 手续费
- 出场：`Z < 0.5`
- 目标：市场中性（Spot Long + Perp Short），优先资金安全

## 快速开始（Micro-Test）

使用内置样例 CSV 做微型验证（不需要交易所密钥）：

```bash
pip install -r requirements.txt
python -m quantenginev5.run --mode micro-test --data data/sample_basis.csv
```

运行后会生成：

- `state.json`：持久化状态（持仓/入场基差/余额）
- `telemetry.jsonl`：结构化 JSON 事件（可供面板读取）

## 实盘（Live）

本仓库提供 Live 框架（基于 `ccxt.pro` 的 `watch_*` 语义）。不同交易所字段/钱包划转 API 存在差异，需要按交易所做适配。

建议把密钥放在环境变量中（不要提交到仓库）：

- `EXCHANGE_ID`（例如 `binance`）
- `API_KEY`
- `API_SECRET`

## 监控面板

```bash
pip install -r requirements.txt
streamlit run quantenginev5/dashboard_app.py
```

面板默认读取当前工作目录下的 `state.json` 和 `telemetry.jsonl`，可在侧边栏改路径。

## 目录说明

- `quantenginev5/context.py`：Context 抽象与回测/实盘实现
- `quantenginev5/riskgate.py`：统一风控拦截（仓位/频率/止损/保证金自平衡）
- `quantenginev5/persistence.py`：状态持久化（`state.json` + `telemetry.jsonl`）
- `quantenginev5/coordinator.py`：撮合双腿原子下单、成交确认与回滚
- `quantenginev5/feed_backtest.py`：CSV 回测数据源，模拟 `watch_*`
