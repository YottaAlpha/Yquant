# tests/execution/test_paper_broker_and_runner.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Unit tests for SQLite PaperBroker persistence, HITL approval, and ExecutionRunner."""

from __future__ import annotations

import pytest

from yquant.core.models import ApprovalStatus, OrderStatus
from yquant.core.storage import SQLiteStorage
from yquant.data import build_synthetic_panel
from yquant.execution import ExecutionRunner, PaperBroker
from yquant.risk import RiskConfig
from yquant.strategy import Strategy


class AlwaysBuyHalfStrategy(Strategy):
    name = "always_buy_half"

    def on_bar(self, ctx):
        if not ctx.has_position():
            ctx.target_weight(0.5, reason="open half position")


class ExitAllStrategy(Strategy):
    name = "exit_all"

    def on_bar(self, ctx):
        if ctx.has_position():
            ctx.sell_all(reason="close position")


def test_paper_broker_restart_persistence_and_hitl_approval_flow(tmp_path):
    db_path = tmp_path / "paper_test.db"
    store = SQLiteStorage(db_path=db_path)
    panel = build_synthetic_panel(["us:AAPL"], start_date="2025-01-02", end_date="2025-03-31")

    broker = PaperBroker.create_account(
        "us_live_sim", profile="us_small_cash", initial_cash=10_000.0, storage=store
    )
    runner = ExecutionRunner(
        broker,
        risk_config=RiskConfig(
            max_position_weight=0.6,
            min_cash_buffer_pct=0.0,
            require_human_approval=True,
            approval_notional_threshold=100.0,
        ),
    )

    # Step 1: HITL pauses order in PENDING_APPROVAL without touching cash/positions.
    d1 = panel.dates[-3]
    summary = runner.step(AlwaysBuyHalfStrategy(), panel, as_of=d1)
    assert len(summary.fills) == 0
    assert len(summary.pending_approvals) == 1
    assert summary.settled_cash == pytest.approx(10_000.0)

    approval_id = summary.pending_approvals[0].approval_id

    # Simulate process restart with brand-new SQLiteStorage + PaperBroker handles.
    reloaded_store = SQLiteStorage(db_path=db_path)
    reloaded_broker = PaperBroker(account_id="us_live_sim", storage=reloaded_store)
    assert len(reloaded_broker.pending_approvals()) == 1

    # Explicitly approve as human using d1 bar -> executes fill & updates SQLite!
    bar_d1 = panel.bars_on(d1)[panel.assets[0]]
    approved_req, fill = reloaded_broker.approve_request(
        approval_id,
        decided_by="alice",
        note="looks good",
        reference_bar=bar_d1,
        risk_config=RiskConfig(max_position_weight=0.6, min_cash_buffer_pct=0.0),
    )
    assert approved_req.status == ApprovalStatus.APPROVED
    assert fill.qty > 0
    assert reloaded_broker.get_state().positions["us:AAPL"].qty == pytest.approx(fill.qty)

    # Next trading day: exit position -> proceeds land in unsettled_lots (US T+1)!
    d2 = panel.dates[-2]
    d3 = panel.dates[-1]
    auto_runner = ExecutionRunner(
        reloaded_broker,
        risk_config=RiskConfig(max_position_weight=1.0, min_cash_buffer_pct=0.0),
    )
    exit_summary = auto_runner.step(ExitAllStrategy(), panel, as_of=d2)
    assert len(exit_summary.fills) == 1
    assert exit_summary.unsettled_cash > 0.0

    # Roll to d3 -> T+1 settlement matures into settled_cash!
    reloaded_broker.roll_day(d3)
    final_state = reloaded_broker.get_state()
    assert final_state.unsettled_cash == pytest.approx(0.0)
    assert final_state.settled_cash > 9000.0


def test_paper_broker_hitl_reject_leaves_account_untouched(tmp_path):
    store = SQLiteStorage(db_path=tmp_path / "reject.db")
    panel = build_synthetic_panel(["us:AAPL"], start_date="2025-01-02", end_date="2025-02-28")
    broker = PaperBroker.create_account("rej1", initial_cash=5000.0, storage=store)
    runner = ExecutionRunner(
        broker,
        risk_config=RiskConfig(max_position_weight=1.0, require_human_approval=True),
    )
    summary = runner.step(AlwaysBuyHalfStrategy(), panel)
    req_id = summary.pending_approvals[0].approval_id
    rejected = broker.reject_request(req_id, decided_by="bob", note="too risky")
    assert rejected.status == ApprovalStatus.REJECTED
    assert rejected.order.status == OrderStatus.REJECTED
    assert broker.get_state().settled_cash == pytest.approx(5000.0)
    assert broker.pending_approvals() == []
