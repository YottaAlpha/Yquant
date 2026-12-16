# Yquant System Architecture

Yquant is a **local-first, beginner-friendly, agent-native quantitative research and execution platform** built on top of `yquoter>=0.5.0` under the **YottaAlpha** organization.

It uses a **hybrid dual-stack monorepo** with an ironclad process boundary:

1. **Deterministic Python Quant Kernel (`src/yquant/`)**: Pure, zero-LLM quantitative engine with an 8-layer AST-enforced unidirectional DAG. Standalone usable via `pip install yquant` without Node.js.
2. **TypeScript Interactive Agent Harness (`harness/`)**: UI-agnostic multi-agent runtime, streaming multi-provider tool-calling client, session store, benchmark evals, and React/Ink interactive TUI communicating with the Python kernel exclusively over a **persistent Stdio MCP Server (`yquant-server`)**.
3. **Shared Contracts (`contracts/schemas/`)**: JSON Schemas exported from Python Pydantic v2 models (`scripts/export_schemas.py`) and verified by TypeScript Zod parsers as the single source of truth.

---

## Python Kernel: 8-Layer Unidirectional DAG

Every package under `src/yquant/` obeys downward-only dependencies verified automatically in `tests/test_architecture.py`:

| Layer | Package | Allowed Internal Imports | Architectural Responsibility |
| :--- | :--- | :--- | :--- |
| L0 | `core` | `core` | Pydantic v2 domain models, config (`~/.yquant/`), stderr logging, SQLite WAL ledger, generic `PluginRegistry` |
| L1 | `profiles` | `core`, `profiles` | Pluggable `MarketAccountProfile` rules (`us_small_cash`, `us_margin_pdt`, `cn_ashare_t1`, `hk_lot`) |
| L2 | `data` | `core`, `data` | `YquoterDataFeed`, multi-asset `MarketDataPanel`, bitemporal `PITView`, SHA-256 `SnapshotStore`, `MockDataFeed` |
| L3 | `risk` | `core`, `profiles`, `risk` | Shared `PortfolioLedger` (T+1 cash/share + PDT), `OrderPlanner`, non-bypassable `HardRiskGate` & HITL approval policy |
| L4 | `strategy` | `core`, `profiles`, `data`, `strategy` | Progressive beginner-to-pro `Strategy` ABC, PIT-safe indicators, `ctx.record()`, `ASTSafetyGate`, `StrategyRegistry` |
| L5 | `engine` | `core`, `profiles`, `data`, `risk`, `strategy`, `engine` | Event-driven `BacktestEngine`, `MetricsCalculator` (with Deflated Sharpe Ratio), 7-point `PitfallDetector`, SVG/HTML/MD reports |
| L6 | `execution` | `core`, `profiles`, `data`, `risk`, `strategy`, `execution` | `Broker` ABC, SQLite-backed `PaperBroker`, `ExecutionRunner` (and V0.2 `AlpacaBroker`) |
| L7 | `interfaces` | `L0..L7` | 5-verb beginner SDK, dual-mode JSON CLI (`yquant`), persistent MCP server (`yquant-server`), cross-agent `SKILL.md` |

### Key Structural Guarantees

- **Zero Backtest–Live Drift**: Both `engine/` (Backtest) and `execution/` (Paper / Live) invoke the exact same `risk/` accounting ledger (`PortfolioLedger`), order planner (`OrderPlanner`), and deterministic `HardRiskGate`.
- **Process-Level Agent–Broker Isolation**: The TypeScript Agent Harness runs in a separate OS process and communicates only over Stdio MCP. Moreover, `paper_approve` is excluded from every LLM role's tool allowlist and can only be invoked by explicit human confirmation.
- **Bitemporal PIT Integrity**: `Bar` records carry UTC `ts`, exchange `trade_date`, extensible `Timeframe`, and `PriceBasis`. `FilingEvent` records strictly gate visibility by `available_at` (`filing_date`), never `report_date`.
- **Rigorous Inside, Simple Outside**: Beginners interact with a 5-verb top-level SDK (`yq.Strategy`, `yq.backtest`, `yq.diagnose`, `yq.paper`, `yq.profiles`), 10-line zero-boilerplate strategies with built-in PIT indicators, explainable risk/pitfall diagnostics, and `yquant new-strategy` scaffolding.
- **Five Extension Points (`entry_points`)**: `yquant.profiles`, `yquant.strategies` (plus arbitrary local file path loading for private alpha), `yquant.brokers`, `yquant.risk_rules`, and `yquant.pitfalls`.
