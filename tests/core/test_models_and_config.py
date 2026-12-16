# tests/core/test_models_and_config.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Unit tests for Layer 0 domain models, config precedence, and plugin registry."""

from __future__ import annotations

from datetime import date, datetime, timezone

import pytest

from yquant.core.config import (
    allow_live_trading,
    get_db_path,
    get_env_setting,
    get_yquant_home,
    reset_config,
)
from yquant.core.models import (
    AssetId,
    Bar,
    CostBreakdown,
    DiagnosticReport,
    OrderIntent,
    PerformanceMetrics,
    PitfallCheckResult,
    PitfallSeverity,
    PortfolioState,
    Position,
    SettlementLot,
)
from yquant.core.registry import PluginRegistry


def test_asset_id_parsing_and_market_inference():
    assert AssetId.parse("us:aapl").canonical == "us:AAPL"
    assert AssetId.parse("600519").canonical == "cn:600519"
    assert AssetId.parse("00700").canonical == "hk:00700"
    assert AssetId.parse("NVDA").canonical == "us:NVDA"
    assert AssetId.parse("NVDA", default_market="us") == AssetId(market="us", code="NVDA")
    with pytest.raises(ValueError):
        AssetId.parse("   ")


def test_bar_normalizes_naive_timestamp_to_utc():
    bar = Bar(
        asset=AssetId.parse("us:AAPL"),
        ts=datetime(2026, 1, 5, 21, 0, 0),
        trade_date=date(2026, 1, 5),
        open=180.0,
        high=185.0,
        low=179.0,
        close=184.0,
        volume=1_000_000,
    )
    assert bar.ts.tzinfo == timezone.utc


def test_order_intent_ergonomic_constructors():
    a = OrderIntent.target_weight("AAPL", 0.5, reason="golden cross")
    assert a.asset.canonical == "us:AAPL"
    assert a.kind == "target_weight"
    assert a.value == 0.5

    b = OrderIntent.sell_all("600519", reason="exit")
    assert b.asset.canonical == "cn:600519"
    assert b.kind == "sell_all"


def test_portfolio_state_equity_and_drawdown_properties():
    asset = AssetId.parse("us:AAPL")
    state = PortfolioState(
        account_id="demo",
        initial_cash=10000.0,
        settled_cash=4000.0,
        unsettled_lots=[
            SettlementLot(amount=1000.0, trade_date=date(2026, 1, 5), settle_date=date(2026, 1, 6))
        ],
        positions={
            asset.canonical: Position(
                asset=asset, qty=20.0, avg_cost=190.0, last_price=200.0, locked_qty=5.0
            )
        },
        peak_equity=10000.0,
        day_start_equity=9500.0,
    )
    assert state.unsettled_cash == pytest.approx(1000.0)
    assert state.total_cash == pytest.approx(5000.0)
    assert state.market_value == pytest.approx(4000.0)
    assert state.equity == pytest.approx(9000.0)
    assert state.drawdown_pct == pytest.approx(0.10)
    assert state.positions[asset.canonical].sellable_qty == pytest.approx(15.0)


def test_cost_breakdown_totals():
    c = CostBreakdown(commission=5.0, tax=2.5, regulatory_fee=0.5, slippage_cost=1.2)
    assert c.total_fees == pytest.approx(8.0)
    assert c.total_friction == pytest.approx(9.2)


def test_diagnostic_report_summary_renders_traffic_lights():
    report = DiagnosticReport(
        backtest_run_id="bt_1",
        strategy_name="sma_cross",
        profile_name="us_small_cash",
        overall_severity=PitfallSeverity.WARN,
        passed_count=1,
        warn_count=1,
        fail_count=0,
        metrics=PerformanceMetrics(
            total_return_pct=12.5,
            benchmark_return_pct=10.0,
            excess_return_pct=2.5,
            sharpe_ratio=1.1,
            max_drawdown_pct=8.4,
            total_trades=6,
            fee_drag_pct=0.35,
        ),
        checks=[
            PitfallCheckResult(
                check_name="lookahead",
                title="Prefix-Invariance Look-Ahead",
                severity=PitfallSeverity.PASS,
                summary="No look-ahead bias detected.",
                plain_explanation="Decisions remained identical on truncated prefixes.",
                suggestion="",
            ),
            PitfallCheckResult(
                check_name="concentration",
                title="Profit Concentration",
                severity=PitfallSeverity.WARN,
                summary="Top trade accounts for 65% of gains.",
                plain_explanation="A single winning trade drove most returns.",
                suggestion="Test across a longer window or multiple assets.",
            ),
        ],
    )
    text = report.summary()
    assert "[YELLOW / WARN]" in text
    assert "[GREEN / PASS]" in text
    assert "Tip: Test across a longer window" in text


def test_config_env_precedence(monkeypatch, tmp_path):
    reset_config()
    custom_home = tmp_path / "custom_yquant"
    monkeypatch.setenv("YQUANT_HOME", str(custom_home))
    monkeypatch.setenv("YQUANT_ALLOW_LIVE", "1")
    assert get_yquant_home() == custom_home.resolve()
    assert get_db_path() == (custom_home / "yquant.db").resolve()
    assert allow_live_trading() is True
    assert get_env_setting("NON_EXISTENT_YQUANT_KEY", "fallback") == "fallback"
    monkeypatch.delenv("YQUANT_ALLOW_LIVE")
    assert allow_live_trading() is False


def test_plugin_registry_register_and_lookup():
    reg: PluginRegistry[int] = PluginRegistry("yquant.test_nonexistent_group")
    reg.register("Alpha", 42)
    assert reg.has("alpha")
    assert reg.get("ALPHA") == 42
    assert reg.names() == ["alpha"]
    with pytest.raises(ValueError):
        reg.register("alpha", 99, overwrite=False)
    assert reg.unregister("alpha") == 42
    with pytest.raises(KeyError):
        reg.get("alpha")
