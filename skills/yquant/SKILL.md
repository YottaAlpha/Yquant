---
name: yquant
description: Local-first quantitative backtesting, 7-point pitfall & anti-overfitting diagnostics (look-ahead, OOS decay, parameter sensitivity, cost stress), HardRiskGate compliance (US/CN/HK profiles), and SQLite paper trading via Yquant.
---

# Yquant Quantitative Research & Risk-Gated Execution Skill

Yquant provides deterministic cross-market backtesting, automated 7-point pitfall
diagnostics, pluggable market rules (`us_small_cash`, `us_margin_pdt`,
`cn_ashare_t1`, `hk_lot`), and crash-safe local SQLite paper trading built on
top of `yquoter>=0.5.0`.

## 1. Safety & Grounding Invariants

1. **Always validate untrusted or AI-generated strategy code first:** Run
   `validate_strategy_code` (or `yquant validate <file> --json`) before executing
   any generated Python strategy.
2. **Never fabricate metrics:** Cite returns, Sharpe, drawdown, benchmark
   comparison, trade count, and pitfall severities strictly from `run_backtest`
   or `diagnose_strategy` tool outputs.
3. **Never bypass `HardRiskGate` or auto-approve `paper_approve`:**
   `paper_approve` is a **human-only** action. When `paper_step` queues an order
   into `pending_approvals`, present the order details and Risk Gate summary to
   the user and let the user explicitly approve or reject it.
4. **Track multiple testing honestly:** Pin a dataset snapshot via
   `create_snapshot` before iterative refinement so `diagnose_strategy` records
   cumulative `trials_count` and computes the Deflated Sharpe Ratio (DSR).

## 2. Execution Mode Selection

1. **MCP Server (Preferred when connected):** Invoke `yquant_status`,
   `list_profiles`, `create_snapshot`, `inspect_market_context`,
   `validate_strategy_code`, `run_backtest`, `diagnose_strategy`,
   `paper_create_account`, `paper_status`, `paper_step`.
2. **JSON CLI (Universal fallback):** Run `yquant <command> ... --json` (or
   `python -m yquant <command> ... --json`). `stdout` emits a single JSON
   envelope while diagnostic logs go strictly to `stderr`.

## 3. Core Beginner-to-Pro Workflow

1. **Inspect context & rules:** Call `list_profiles` and `create_snapshot` /
   `inspect_market_context` to ground the strategy in real volatility, drawdown,
   and market profile constraints (T+1, GFV, PDT, lot sizes).
2. **Write clean readable strategy code:** Use Yquant's 10-line `Strategy` API
   with built-in PIT-safe indicators (`ctx.ma()`, `ctx.ema()`, `ctx.rsi()`,
   `ctx.boll()`, `ctx.atr()`, `ctx.cross_above()`, `ctx.cross_below()`),
   imperative order helpers (`ctx.target_weight()`, `ctx.sell_all()`), and
   `ctx.record()` for decision transparency.
3. **Validate & audit:** Run `validate_strategy_code`, then `diagnose_strategy`
   to execute all 7 deterministic checks (Dynamic Prefix-Invariance Look-Ahead,
   Buy & Hold Beat, Walk-Forward OOS Decay, ±20% Parameter Sensitivity Cliff,
   1x/2x/3x Cost Stress, Profit Concentration, and Market Rule/Risk Clipping).
4. **Coach honestly:** Report every `FAIL` and `WARN` plainly with actionable
   hypotheses; cap iterative refinement to avoid p-hacking.
5. **Paper-first progression:** Only after passing diagnostics, initialize a
   local account with `paper_create_account` and run `paper_step` with
   `require_approval=true`.

## 4. On-Demand References

- [Market Profiles & HardRiskGate Rules](references/profiles-and-risk.md)
- [Multi-Agent Research & Coaching Workflow](references/multi-agent-workflow.md)
- [Yquoter <-> Yquant Cross-Skill Interop Protocol](references/yquoter-interop.md)
