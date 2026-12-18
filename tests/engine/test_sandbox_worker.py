# tests/engine/test_sandbox_worker.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Unit tests for the credential-stripped, timeout-bounded isolated strategy worker."""

from __future__ import annotations

import pytest

from yquant.core.exceptions import StrategySafetyError
from yquant.core.models import BacktestConfig
from yquant.data import build_synthetic_panel
from yquant.engine import (
    BacktestEngine,
    build_sanitized_worker_env,
    run_isolated_backtest,
    run_isolated_diagnose,
)
from yquant.strategy.safety import ASTSafetyGate

CLEAN_STRATEGY_CODE = """
import yquant as yq

class IsolatedDemoStrategy(yq.Strategy):
    fast = 5
    slow = 15

    def on_bar(self, ctx):
        if ctx.cross_above(ctx.ma(self.fast), ctx.ma(self.slow)):
            ctx.target_weight(0.8, reason="golden cross")
        elif ctx.cross_below(ctx.ma(self.fast), ctx.ma(self.slow)) and ctx.has_position():
            ctx.sell_all(reason="death cross")
"""

INFINITE_LOOP_CODE = """
import yquant as yq

class RunawayLoopStrategy(yq.Strategy):
    def on_bar(self, ctx):
        while True:
            pass
"""


def test_worker_env_strips_broker_and_llm_credentials(monkeypatch, tmp_path):
    """Sanitized worker environment must strip broker/LLM secrets and confine YQUANT_HOME."""
    monkeypatch.setenv("ALPACA_API_KEY", "pk_live_secret")
    monkeypatch.setenv("ALPACA_SECRET_KEY", "sk_live_secret")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-secret")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-secret")
    monkeypatch.setenv("IBKR_PASSWORD", "hunter2")
    monkeypatch.setenv("YQUANT_ALLOW_LIVE", "true")

    env = build_sanitized_worker_env(tmp_path)
    for forbidden in (
        "ALPACA_API_KEY",
        "ALPACA_SECRET_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "IBKR_PASSWORD",
    ):
        assert forbidden not in env
    assert env["YQUANT_ALLOW_LIVE"] == "false"
    assert env["YQUANT_SANDBOX_WORKER"] == "1"
    assert env["YQUANT_HOME"] == str(tmp_path / "yquant_home")


def test_isolated_worker_matches_in_process_engine_and_enforces_timeout():
    """Clean strategy matches in-process BacktestEngine; runaway loop is killed by timeout."""
    panel = build_synthetic_panel(["us:AAPL"], start_date="2025-01-02", end_date="2025-04-30")
    cfg = BacktestConfig(profile_name="us_small_cash", initial_cash=10_000.0)

    # Compare isolated subprocess backtest against in-process reference.
    cls = ASTSafetyGate().load_strategy_class(CLEAN_STRATEGY_CODE)
    in_proc = BacktestEngine().run(cls(), panel, config=cfg)
    isolated = run_isolated_backtest(CLEAN_STRATEGY_CODE, panel, config=cfg, timeout_seconds=25.0)
    assert isolated.metrics.total_return_pct == pytest.approx(in_proc.metrics.total_return_pct)
    assert isolated.metrics.total_trades == in_proc.metrics.total_trades
    assert len(isolated.fills) == len(in_proc.fills)

    # Isolated 7-point diagnostic runs cleanly in the restricted child worker.
    bt_res, diag = run_isolated_diagnose(CLEAN_STRATEGY_CODE, panel, config=cfg, timeout_seconds=35.0)
    assert bt_res.metrics.total_trades == in_proc.metrics.total_trades
    assert len(diag.checks) == 7

    # Infinite-loop strategy must be terminated cleanly by the hard wall-clock timeout.
    with pytest.raises(StrategySafetyError, match="timeout"):
        run_isolated_backtest(INFINITE_LOOP_CODE, panel, config=cfg, timeout_seconds=2.0)
