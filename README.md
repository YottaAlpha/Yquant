# Yquant

[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat&logo=python&logoColor=white)](https://www.python.org/)
[![TypeScript](https://img.shields.io/badge/TypeScript-5.8-3178C6?style=flat&logo=typescript&logoColor=white)](https://www.typescriptlang.org/)
[![License](https://img.shields.io/badge/License-Apache_2.0-green?style=flat)](./LICENSE)

![Yquant Social Banner](assets/yquant_banner.png)

**Local-First, Beginner-Friendly, Agent-Native Quantitative Research & Execution Platform** — built on [`yquoter>=0.5.0`](https://github.com/YottaAlpha/Yquoter) under the **YottaAlpha** organization.

---

## Why Yquant?

Most quantitative tools leave beginners stranded between heavy institutional engines (Backtrader / Qlib), closed cloud platforms (QuantConnect / JoinQuant), and unverified LLM chat demos (TradingAgents).

Yquant bridges that gap with a **hybrid dual-stack architecture**:

1. **Zero-Friction Cross-Market Data (`yquoter>=0.5.0`)**: US / CN (A-share) / HK historical OHLCV, live quotes, and bitemporal SEC EDGAR filings (`filing_date` PIT-gated) out of the box.
2. **10-Line Beginner Strategy Authoring ("Rigorous Inside, Simple Outside")**: Plain class attributes, built-in PIT-safe indicators (`ctx.ma()`, `ctx.rsi()`, `ctx.boll()`, `ctx.atr()`, `ctx.cross_above()`), imperative orders (`ctx.target_weight()`, `ctx.sell_all()`), and `ctx.record()` decision journaling — zero boilerplate, no Node.js required for pure Python users.
3. **7-Point Automated Pitfall & Anti-Overfitting Detector**:
   - **Dynamic Prefix-Invariance Look-Ahead Test** (replays truncated prefixes to prove no future data leaked)
   - Buy & Hold Benchmark Comparison
   - Walk-Forward Out-of-Sample (OOS) Decay
   - ±20% Parameter Sensitivity ("Cliff") Check
   - 1x / 2x / 3x Fee & Slippage Stress Test
   - Profit Concentration & Tail Fragility Audit
   - Market Rule & HardRiskGate Clipping Audit + **Deflated Sharpe Ratio (DSR)** multiple-testing tracking
4. **Paper-First Safety & Non-Bypassable `HardRiskGate`**: Pluggable `MarketAccountProfile` rules (`us_small_cash` T+1 GFV guard, `us_margin_pdt` rolling 5-day PDT cap, `cn_ashare_t1` T+1 share lock / 100-share lots / ±10%–20% price limits, `hk_lot` board lots), persistent SQLite WAL `PaperBroker`, drawdown kill switch, and **human-only HITL approval**.
5. **Interactive TypeScript Multi-Agent Harness + React/Ink TUI (`harness/`)**: Separate OS process communicating with the deterministic Python kernel strictly over a **persistent Stdio MCP Server (`yquant-server`)** — featuring a typed state machine (`ContextAnalyst → StrategyArchitect → ASTSafetyGate → DeterministicAudit → CriticCoach → CitationGrounder`), budget & stagnation guards, JSONL session checkpoints, 5-scenario benchmark evals, and human-only HITL approval prompts.

---

## Quick Start (Pure Python — Zero Node.js Needed)

### Installation

```bash
pip install -e .          # Core deterministic Python kernel (requires yquoter>=0.5.0)
pip install -e ".[all]"   # Add MCP server (mcp), Plotly, and Parquet support
```

### Write & Audit Your First Strategy in 10 Lines

```python
import yquant as yq


class MyFirstTrend(yq.Strategy):
    fast = 10
    slow = 30

    def on_bar(self, ctx):
        ma_fast = ctx.ma(self.fast)
        ma_slow = ctx.ma(self.slow)
        ctx.record(ma_fast=ma_fast, ma_slow=ma_slow)

        if ctx.cross_above(ma_fast, ma_slow):
            ctx.target_weight(0.85, reason="Golden cross")
        elif ctx.cross_below(ma_fast, ma_slow) and ctx.has_position():
            ctx.sell_all(reason="Death cross")


# One-line backtest + 7-point pitfall health check (pass use_mock=True to try offline!)
result, report = yq.diagnose(
    MyFirstTrend(),
    symbols="us:AAPL",
    start="2024-01-01",
    profile="us_small_cash",
)
print(report.summary())
```

### Dual-Mode JSON CLI (`yquant`)

```bash
# Scaffold a heavily commented starter strategy file
yquant new-strategy MyTrend --template sma_cross

# Run ASTSafetyGate & 7-point pitfall diagnostic
yquant validate mytrend.py --json
yquant diagnose mytrend.py --symbols us:AAPL --start 2024-01-01 --profile us_small_cash --report report.html

# Persistent SQLite Paper Trading with HardRiskGate & Human-in-the-Loop Approval
yquant paper create us_demo --profile us_small_cash --cash 10000
yquant paper step us_demo --strategy mytrend.py --symbols us:AAPL --require-approval
yquant paper status us_demo
yquant paper approve <approval_id>

# Install the cross-agent SKILL.md for Claude Code / Codex / Antigravity
yquant skill install --target all --scope user
```

---

## Interactive TypeScript Dual-MCP Agent Harness (`harness/`)

Launch the streaming React/Ink terminal multi-agent workspace connected in parallel over persistent Stdio MCP to **BOTH `yquant-server` (13 quant/risk/paper tools) AND `yquoter-server` (17 symbol-search/quote/profile/filings/news/report tools)**:

```bash
cd harness
npm install

# Configure any LLM provider key (same env vars as Yquoter: DEEPSEEK_API_KEY, OPENAI_API_KEY, CLAUDE_API_KEY, GEMINI_API_KEY)
# Start interactive Dual-MCP TUI (supports /search, /quote, /info, /filings, /news, /diagnose, /research, /paper, /approve):
npm run dev -- --profile us_small_cash --symbols us:AAPL

# Or run headless JSON multi-agent research:
npm run dev -- run --idea "Low-turnover dual moving average trend strategy" --symbols us:AAPL --json

# Run offline 5-scenario pitfall benchmark evals:
npm run evals
```

---

## External Dual-MCP Integration (Claude Code / Codex / Antigravity / Cursor)

```json
{
  "mcpServers": {
    "yquoter": {
      "command": "yquoter-server"
    },
    "yquant": {
      "command": "yquant-server"
    }
  }
}
```

Or install the cross-agent Skill directly from GitHub:

```bash
npx skills add YottaAlpha/Yquant
```

---

## Documentation & Examples

- [System Architecture Specification](docs/architecture.md) — 8-layer Python DAG, shared `risk/` kernel, process-level Agent–Broker isolation, and shared JSON Schema contracts
- [5-Lesson Beginner Strategy Cookbook](docs/beginner_guide.md) — step-by-step guide from 10-line strategies to paper trading
- [Examples](examples/) — `quickstart_backtest.py`, `private_strategy_example.py`, and `pitfall_trap_demo.py`

## License

Apache License 2.0. See [LICENSE](./LICENSE) for details.
