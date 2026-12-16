# Yquoter <-> Yquant Cross-Skill Interop Protocol

When both the **`yquoter`** and **`yquant`** skills (or MCP servers `yquoter-server` and `yquant-server`) are available in the same agent session, follow this strict division of labor to deliver grounded end-to-end research-to-execution workflows:

## 1. Clear Responsibility Boundary

| Phase | Owner Skill / Server | Core Tools |
| :--- | :--- | :--- |
| **1. Ticker Discovery & Due Diligence** | **`yquoter`** (`yquoter-server`) | `stock_search`, `stock_profile`, `stock_factors`, `stock_financials`, `stock_filings`, `stock_news`, `stock_report` |
| **2. PIT Dataset Freezing & Context** | **`yquant`** (`yquant-server`) | `create_snapshot` (freezes OHLCV + SEC filings + company profiles + PIT financials with SHA-256 checksum), `inspect_market_context` |
| **3. Strategy Authoring & AST Safety** | **`yquant`** (`yquant-server`) | `validate_strategy_code` (`ASTSafetyGate`) |
| **4. Backtest & 7-Point Pitfall Audit** | **`yquant`** (`yquant-server`) | `run_backtest`, `diagnose_strategy` (Prefix-Invariance Look-Ahead, OOS decay, parameter cliff, 1x/2x/3x friction, concentration, rule/sector clipping, DSR) |
| **5. Paper Trading & Human-Only HITL** | **`yquant`** (`yquant-server`) | `paper_create_account`, `paper_status`, `paper_step` (LLM may propose; **`paper_approve` is strictly human-only!**) |

## 2. Standard Handoff Pipeline

1. **Resolve ambiguous company names with `yquoter`**: Call `stock_search` (e.g., `"NVIDIA"` -> `us:NVDA`, `"茅台"` -> `cn:600519`) before invoking Yquant.
2. **Pull qualitative catalysts & filings with `yquoter`**: Inspect `stock_profile` (industry/sector), `stock_filings` (10-K/10-Q/8-K), `stock_financials`, and `stock_news` to spot earnings risks, dilution, or peer sector concentration before designing a strategy.
3. **Freeze a deterministic PIT snapshot in `yquant`**: Call `create_snapshot` with the resolved symbols and date range so every subsequent backtest and pitfall iteration uses bit-identical data and tracks cumulative `trials_count` honestly.
4. **Combine fundamental guardrails + sector caps**: Use `ctx.latest_financial()`, `ctx.filings()`, and `ctx.industry()` inside `yq.Strategy`, and set `max_industry_weight` in `BacktestConfig` / `RiskConfig` whenever holding multiple peer stocks.
5. **Audit honestly before paper trading**: Require a passing `prefix_invariance_lookahead` check and resilient `cost_stress` before proposing `paper_step`.
