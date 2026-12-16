# tests/engine/test_backtest_and_pitfalls.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Unit tests for BacktestEngine, Deflated Sharpe, 7-point PitfallDetector, and Reports."""

from __future__ import annotations

import pytest

from yquant.core.models import BacktestConfig, PitfallSeverity
from yquant.data import build_synthetic_panel
from yquant.engine import (
    BacktestEngine,
    PitfallDetector,
    render_equity_svg,
    render_html_report,
    render_markdown_report,
)
from yquant.strategy import (
    MomentumRotationStrategy,
    SMACrossStrategy,
    Strategy,
)


class SneakyLookAheadStrategy(Strategy):
    """Intentionally peeks at the future end-of-panel price to verify dynamic detection."""

    name = "sneaky_lookahead"

    def on_bar(self, ctx):
        # Deliberately cheats by reading the full backing panel's last close.
        full_df = ctx._pit._panel._dfs[ctx.universe[0]]
        final_close = float(full_df["close"].iloc[-1])
        if ctx.close < final_close * 0.98 and not ctx.has_position():
            ctx.target_weight(0.9, reason="peeked at future final price")
        elif ctx.close >= final_close and ctx.has_position():
            ctx.sell_all(reason="peeked at future peak")


class HighChurnStrategy(Strategy):
    """Flips between 90% invested and cash every single day to test GFV and cost stress."""

    name = "high_churn"

    def on_start(self, ctx):
        self._step = 0

    def on_bar(self, ctx):
        self._step += 1
        if self._step % 2 == 1:
            ctx.target_weight(0.95, reason="daily churn buy")
        else:
            ctx.sell_all(reason="daily churn sell")


def test_backtest_engine_runs_sma_and_multi_asset_rotation():
    engine = BacktestEngine()
    panel = build_synthetic_panel(
        ["us:AAPL", "us:MSFT", "us:NVDA"],
        start_date="2024-01-02",
        end_date="2025-06-30",
        regime="trend_cycles",
        seed=7,
    )
    rot = MomentumRotationStrategy(lookback=15, top_k=2, rebalance_days=10)
    res = engine.run(
        rot,
        panel,
        config=BacktestConfig(profile_name="us_small_cash", initial_cash=10_000.0),
    )
    assert len(res.equity_curve) == len(panel.dates)
    assert res.metrics.total_trades > 0
    assert res.snapshot_id is None
    assert res.metrics.deflated_sharpe_ratio is not None


def test_dynamic_prefix_invariance_catches_sneaky_lookahead():
    panel = build_synthetic_panel(
        ["us:AAPL"],
        start_date="2024-01-02",
        end_date="2025-06-30",
        regime="trend_cycles",
        seed=11,
    )
    detector = PitfallDetector()

    # Clean SMA strategy passes dynamic prefix-invariance look-ahead test.
    _, clean_report = detector.diagnose(SMACrossStrategy(fast=10, slow=30), panel)
    la_clean = next(c for c in clean_report.checks if c.check_name == "prefix_invariance_lookahead")
    assert la_clean.severity == PitfallSeverity.PASS

    # Sneaky look-ahead strategy MUST FAIL prefix-invariance check!
    _, cheat_report = detector.diagnose(SneakyLookAheadStrategy(), panel)
    la_cheat = next(c for c in cheat_report.checks if c.check_name == "prefix_invariance_lookahead")
    assert la_cheat.severity == PitfallSeverity.FAIL
    assert "LOOK-AHEAD BIAS DETECTED" in la_cheat.summary
    assert cheat_report.overall_severity == PitfallSeverity.FAIL


def test_profit_concentration_detector_flags_single_outlier_regime():
    panel = build_synthetic_panel(
        ["us:AAPL"],
        start_date="2024-01-02",
        end_date="2025-06-30",
        regime="single_outlier",
        seed=21,
    )
    detector = PitfallDetector()
    _, report = detector.diagnose(SMACrossStrategy(fast=5, slow=20), panel)
    conc = next(c for c in report.checks if c.check_name == "profit_concentration")
    assert conc.severity in {PitfallSeverity.WARN, PitfallSeverity.FAIL}


def test_high_churn_under_us_small_cash_and_cn_t1_triggers_rule_and_cost_alerts():
    panel = build_synthetic_panel(
        ["cn:600519"],
        start_date="2024-01-02",
        end_date="2024-09-30",
        regime="mean_revert",
        seed=33,
    )
    detector = PitfallDetector()
    _, report = detector.diagnose(
        HighChurnStrategy(),
        panel,
        config=BacktestConfig(profile_name="cn_ashare_t1", initial_cash=100_000.0),
        trials_count=8,
    )
    cost_chk = next(c for c in report.checks if c.check_name == "cost_stress")
    assert cost_chk.severity == PitfallSeverity.FAIL
    assert report.multiple_testing_warning is not None
    assert "8 strategy trials" in report.multiple_testing_warning


def test_svg_markdown_and_html_report_generation():
    panel = build_synthetic_panel(["us:AAPL"], start_date="2024-01-02", end_date="2024-12-31")
    detector = PitfallDetector()
    result, report = detector.diagnose(SMACrossStrategy(fast=10, slow=30), panel)

    svg = render_equity_svg(result)
    assert svg.startswith("<svg") and "</svg>" in svg

    md = render_markdown_report(result, report)
    assert "data:image/svg+xml;base64," in md
    assert "7-Point Pitfall Diagnostic" in md

    html_doc = render_html_report(result, report)
    assert "<!DOCTYPE html>" in html_doc and "<svg" in html_doc
    assert "7-Point Pitfall Diagnostic" in html_doc
