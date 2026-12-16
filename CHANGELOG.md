# Changelog

All notable changes to Yquant are documented in this file.

## [0.1.0] — 2026-12-16

### Added
- **Dual-Stack Architecture**: Deterministic 8-layer AST-enforced Python quant kernel (`src/yquant/`) paired with a UI-agnostic TypeScript Interactive Agent Harness + React/Ink TUI (`harness/`) connected over a persistent Stdio MCP server (`yquant-server`).
- **Canonical Contracts (`contracts/schemas/`)**: 17 Pydantic v2 JSON Schemas exported via `scripts/export_schemas.py` and Zod-validated in TypeScript.
- **Pluggable `MarketAccountProfile`s**: Built-in `us_small_cash` (T+1 GFV guard), `us_margin_pdt` (rolling 5-day PDT limit), `cn_ashare_t1` (T+1 share lock, 100-share buy lots, ±10%/±20% price limits, sell stamp duty), and `hk_lot` (per-symbol board lots, T+2 settlement, bilateral stamp duty).
- **PIT Data Layer (`data/`)**: `YquoterDataFeed` wrapping `yquoter>=0.5.0`, multi-asset aligned `MarketDataPanel`, bitemporal `PITView` gating SEC filings strictly by `filing_date`, immutable SHA-256 `SnapshotStore`, and offline `MockDataFeed`.
- **Shared Risk & Accounting Kernel (`risk/`)**: Unified `PortfolioLedger`, `OrderPlanner`, and non-bypassable 8-rule `HardRiskGate` (including drawdown kill switch & HITL approval gate) shared identically by Backtest and Paper execution.
- **Progressive Beginner Strategy API (`strategy/`)**: 10-line zero-boilerplate `Strategy`, scalar-friendly PIT indicators (`IndicatorValue`), `ctx.record()` decision journal, `ASTSafetyGate`, 3 built-in templates, and `yquant new-strategy` scaffolder.
- **Deterministic Engine & 7-Point `PitfallDetector` (`engine/`)**: Event-driven `BacktestEngine`, `MetricsCalculator` with Deflated Sharpe Ratio (DSR), Dynamic Prefix-Invariance Look-Ahead Test, Walk-Forward OOS decay, ±20% Parameter Sensitivity cliff, 1x/2x/3x Cost Stress, Profit Concentration, Rule/Risk Clipping Audit, and zero-dep SVG/Markdown/HTML reports.
- **Crash-Safe Local `PaperBroker` (`execution/`)**: SQLite WAL-persisted paper trading with T+1 settlement rollover and explicit human-only HITL approval queue.
- **Triple Agent-Native Interfaces (`interfaces/`, `skills/yquant/`)**: 5-verb beginner SDK, dual-mode JSON CLI (`yquant`), persistent 13-tool MCP server (`yquant-server`), and byte-parity cross-agent `SKILL.md`.
- **TypeScript Multi-Agent Harness & Evals (`harness/`)**: Streaming multi-provider tool-calling LLM adapters, `ScopedToolExecutor` (excluding `paper_approve` from every LLM role), `BudgetTracker`, `StagnationDetector`, `ContextCompactor`, programmatic `CitationGrounder`, append-only JSONL `SessionStore`, typed `GraphRunner`, React/Ink TUI + headless CLI, and 5-scenario quant pitfall benchmark eval suite.
