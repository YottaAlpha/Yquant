# yquant/engine/__init__.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Layer 5 deterministic backtest engine, metrics/DSR, 7-point pitfall detector, and reports."""

from yquant.engine.backtest import BacktestEngine
from yquant.engine.metrics import (
    MetricsCalculator,
    compute_deflated_sharpe_ratio,
    compute_equal_weight_benchmark,
)
from yquant.engine.pitfalls import (
    BenchmarkBeatCheck,
    CostStressCheck,
    ParameterSensitivityCheck,
    PitfallAuditContext,
    PitfallCheck,
    PitfallDetector,
    PrefixInvarianceLookAheadCheck,
    ProfitConcentrationCheck,
    RuleAndRiskClippingCheck,
    WalkForwardOOSCheck,
    default_pitfall_checks,
)
from yquant.engine.reporting import (
    render_equity_svg,
    render_html_report,
    render_markdown_report,
)
from yquant.engine.sandbox_worker import (
    build_sanitized_worker_env,
    run_isolated_backtest,
    run_isolated_diagnose,
)

__all__ = [
    "BacktestEngine",
    "MetricsCalculator",
    "compute_deflated_sharpe_ratio",
    "compute_equal_weight_benchmark",
    "PitfallAuditContext",
    "PitfallCheck",
    "PitfallDetector",
    "PrefixInvarianceLookAheadCheck",
    "BenchmarkBeatCheck",
    "WalkForwardOOSCheck",
    "ParameterSensitivityCheck",
    "CostStressCheck",
    "ProfitConcentrationCheck",
    "RuleAndRiskClippingCheck",
    "default_pitfall_checks",
    "render_equity_svg",
    "render_markdown_report",
    "render_html_report",
    "build_sanitized_worker_env",
    "run_isolated_backtest",
    "run_isolated_diagnose",
]
