# Multi-Agent Research & Coaching Workflow

When helping a beginner turn a trading idea into a verified strategy:

1. **Context Analyst**: Call `create_snapshot` + `inspect_market_context` to record
   volatility, drawdown, trend regime, and recent PIT SEC filings.
2. **Strategy Architect**: Produce annotated, idiomatic Python using `yq.Strategy`
   with plain class-attribute parameters (so `ParameterSensitivityCheck` can
   automatically perturb them) and `ctx.record()` logging.
3. **AST Safety Gate**: Call `validate_strategy_code` before running any code.
   Fix syntax or forbidden import/look-ahead violations immediately.
4. **Deterministic Verification Oracle**: Call `diagnose_strategy` against the
   pinned `snapshot_id` so all 7 pitfall checks and cumulative `trials_count`
   Deflated Sharpe Ratios are computed objectively.
5. **Critic / Quant Coach**: Deliver an honest plain-language critique citing
   exact metrics from `DiagnosticReport`. Never recommend live trading if
   `prefix_invariance_lookahead` fails or `cost_stress` collapses at 2x friction.
