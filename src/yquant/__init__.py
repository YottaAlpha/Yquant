# yquant/__init__.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Yquant: Local-first, beginner-friendly, agent-native quantitative platform.

Beginner 5-verb quickstart surface:
    - ``yq.Strategy``: write a clean 10-line strategy with built-in PIT indicators.
    - ``yq.backtest(...)``: run an event-driven backtest with Yquoter data & market rules.
    - ``yq.diagnose(...)``: run the 7-point automated pitfall & anti-overfitting audit.
    - ``yq.paper_create(...)`` / ``yq.paper_step(...)`` / ``yq.paper_status(...)``:
      run crash-safe local SQLite paper trading guarded by ``HardRiskGate``.
    - ``yq.list_profiles()`` / ``yq.get_profile(...)``: inspect US/CN/HK market rules.
"""

from __future__ import annotations

import logging

__version__ = "0.1.0"

from yquant.core.logger import enable_file_logging, get_logger, setup_logging
from yquant.core.models import (
    AssetId,
    BacktestConfig,
    BacktestResult,
    CompanyProfile,
    CorporateAction,
    CorporateActionType,
    DiagnosticReport,
    FillPolicy,
    FinancialRecord,
    OrderIntent,
    PaperExecutionState,
    PitfallSeverity,
    PriceBasis,
    Timeframe,
)
from yquant.data import (
    DataFeed,
    MarketDataPanel,
    MockDataFeed,
    PITView,
    SnapshotStore,
    YquoterDataFeed,
    build_synthetic_panel,
)
from yquant.engine import (
    BacktestEngine,
    PitfallDetector,
    render_equity_svg,
    render_html_report,
    render_markdown_report,
)
from yquant.execution import (
    Broker,
    ExecutionRunner,
    PaperBroker,
    PaperStepSummary,
    list_brokers,
    register_broker,
)
from yquant.interfaces.sdk import (
    backtest,
    create_snapshot,
    diagnose,
    inspect_market_context,
    paper_approve,
    paper_create,
    paper_status,
    paper_step,
    validate_strategy_code,
)
from yquant.profiles import (
    CNAShareT1Profile,
    HKLotProfile,
    MarketAccountProfile,
    USMarginPDTProfile,
    USSmallCashProfile,
    get_profile,
    list_profiles,
    register_profile,
)
from yquant.risk import (
    HardRiskGate,
    OrderPlanner,
    PortfolioLedger,
    RiskConfig,
)
from yquant.strategy import (
    ASTSafetyGate,
    MomentumRotationStrategy,
    RSIReversionStrategy,
    SMACrossStrategy,
    Strategy,
    StrategyContext,
    list_strategies,
    load_strategy_from_file,
    register_strategy,
    render_strategy_template,
    resolve_strategy,
)

# Configure stderr logging with zero import-time filesystem side effects.
setup_logging(level=logging.WARNING)
logger = get_logger(__name__)

__all__ = [
    "__version__",
    "enable_file_logging",
    "get_logger",
    "setup_logging",
    # 5-verb beginner facade
    "Strategy",
    "StrategyContext",
    "backtest",
    "diagnose",
    "create_snapshot",
    "inspect_market_context",
    "validate_strategy_code",
    "paper_create",
    "paper_step",
    "paper_status",
    "paper_approve",
    "get_profile",
    "list_profiles",
    # Core models & types
    "AssetId",
    "BacktestConfig",
    "BacktestResult",
    "CompanyProfile",
    "CorporateAction",
    "CorporateActionType",
    "DiagnosticReport",
    "FillPolicy",
    "FinancialRecord",
    "OrderIntent",
    "PaperExecutionState",
    "PitfallSeverity",
    "PriceBasis",
    "Timeframe",
    # Profiles
    "MarketAccountProfile",
    "USSmallCashProfile",
    "USMarginPDTProfile",
    "CNAShareT1Profile",
    "HKLotProfile",
    "register_profile",
    # Data
    "DataFeed",
    "MarketDataPanel",
    "PITView",
    "SnapshotStore",
    "YquoterDataFeed",
    "MockDataFeed",
    "build_synthetic_panel",
    # Risk & Accounting
    "HardRiskGate",
    "OrderPlanner",
    "PortfolioLedger",
    "RiskConfig",
    # Strategy & Safety
    "ASTSafetyGate",
    "SMACrossStrategy",
    "RSIReversionStrategy",
    "MomentumRotationStrategy",
    "list_strategies",
    "load_strategy_from_file",
    "register_strategy",
    "render_strategy_template",
    "resolve_strategy",
    # Engine & Reporting
    "BacktestEngine",
    "PitfallDetector",
    "render_equity_svg",
    "render_markdown_report",
    "render_html_report",
    # Execution
    "Broker",
    "PaperBroker",
    "ExecutionRunner",
    "PaperStepSummary",
    "list_brokers",
    "register_broker",
]
