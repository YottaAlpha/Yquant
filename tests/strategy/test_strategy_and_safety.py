# tests/strategy/test_strategy_and_safety.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Unit tests for progressive Strategy API, PIT indicators, ASTSafetyGate, and templates."""

from __future__ import annotations

import pytest

from yquant.core.exceptions import StrategySafetyError
from yquant.data import build_synthetic_panel
from yquant.profiles import get_profile
from yquant.risk import PortfolioLedger
from yquant.strategy import (
    ASTSafetyGate,
    Strategy,
    StrategyContext,
    list_strategies,
    load_strategy_from_file,
    render_strategy_template,
    resolve_strategy,
)


class TenLineBeginnerStrategy(Strategy):
    fast = 5
    slow = 15

    def on_bar(self, ctx):
        ma_f = ctx.ma(self.fast)
        ma_s = ctx.ma(self.slow)
        rsi_v = ctx.rsi(14)
        ctx.record(ma_f=ma_f, rsi=rsi_v)
        # Verify both scalar comparison (rsi_v < 80) and crossover work without pandas errors.
        if ctx.cross_above(ma_f, ma_s) and rsi_v < 85:
            ctx.target_weight(0.8, reason="golden cross")
        elif ctx.cross_below(ma_f, ma_s) and ctx.has_position():
            ctx.sell_all(reason="death cross")


def test_beginner_strategy_param_introspection_and_cloning():
    s = TenLineBeginnerStrategy(fast=8)
    assert s.get_params() == {"fast": 8, "slow": 15}
    cloned = s.clone_with_params(slow=25)
    assert cloned.get_params() == {"fast": 8, "slow": 25}
    assert s.get_params() == {"fast": 8, "slow": 15}


def test_context_indicators_and_imperative_intents():
    panel = build_synthetic_panel(["us:AAPL"], start_date="2025-01-02", end_date="2025-04-30")
    prof = get_profile("us_small_cash")
    ledger = PortfolioLedger.create(account_id="t1", profile=prof, initial_cash=10_000.0)
    td = panel.dates[-1]
    ctx = StrategyContext(pit=panel.pit_view(td), portfolio=ledger.state, profile=prof)

    ma5 = ctx.ma(5)
    ema5 = ctx.ema(5)
    rsi14 = ctx.rsi(14)
    upper, mid, lower = ctx.boll(20)
    atr14 = ctx.atr(14)
    roc10 = ctx.roc(10)
    vol20 = ctx.volatility(20)

    assert ma5.is_ready and ema5.is_ready and rsi14.is_ready
    assert upper > mid > lower
    assert atr14 > 0
    assert roc10.is_ready and vol20 > 0
    assert 0.0 <= float(rsi14) <= 100.0

    strat = TenLineBeginnerStrategy()
    strat.on_bar(ctx)
    rec = ctx._drain_recorded()
    assert "ma_f" in rec and "rsi" in rec


def test_ast_safety_gate_accepts_clean_and_blocks_malicious_or_lookahead():
    gate = ASTSafetyGate()

    clean_code = render_strategy_template("CleanTrend", template="sma_cross")
    report = gate.validate(clean_code)
    assert report.is_safe is True
    assert "CleanTrend" in report.strategy_classes

    # Forbidden OS/network import.
    bad_import = """
import os
import yquant as yq
class Evil(yq.Strategy):
    def on_bar(self, ctx):
        os.system("echo bad")
"""
    rep_imp = gate.validate(bad_import)
    assert rep_imp.is_safe is False
    assert any(e.code == "FORBIDDEN_IMPORT" for e in rep_imp.errors)

    # Static look-ahead shift(-1).
    lookahead_code = """
import yquant as yq
class Cheater(yq.Strategy):
    def on_bar(self, ctx):
        df = ctx.history()
        future = df["close"].shift(-1)
        if len(future) > 2:
            ctx.target_weight(0.5)
"""
    rep_la = gate.validate(lookahead_code)
    assert rep_la.is_safe is False
    assert any(e.code == "STATIC_LOOKAHEAD_SHIFT" for e in rep_la.errors)

    # Dunder escape attempt.
    dunder_code = """
import yquant as yq
class Escape(yq.Strategy):
    def on_bar(self, ctx):
        _ = ().__class__.__bases__[0].__subclasses__()
"""
    rep_dunder = gate.validate(dunder_code)
    assert rep_dunder.is_safe is False
    assert any(e.code == "FORBIDDEN_ATTRIBUTE" for e in rep_dunder.errors)

    with pytest.raises(StrategySafetyError):
        gate.load_strategy_class(bad_import)


def test_strategy_templates_and_file_loader(tmp_path):
    assert {s["name"] for s in list_strategies()} >= {
        "sma_cross",
        "rsi_reversion",
        "momentum_rotation",
    }
    assert resolve_strategy("sma_cross", params={"fast": 7}).get_params()["fast"] == 7

    for tpl in ("sma_cross", "rsi_reversion", "momentum_rotation"):
        code = render_strategy_template(f"Demo_{tpl}", template=tpl)
        f = tmp_path / f"{tpl}.py"
        f.write_text(code, encoding="utf-8")
        strat = load_strategy_from_file(str(f), verify_safety=True)
        assert isinstance(strat, Strategy)
