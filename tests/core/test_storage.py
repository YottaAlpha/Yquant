# tests/core/test_storage.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Unit tests for SQLite WAL ledger persistence."""

from __future__ import annotations

from datetime import date

import pytest

from yquant.core.models import (
    ApprovalRequest,
    ApprovalStatus,
    AssetId,
    ExperimentTrial,
    Fill,
    NAVSnapshot,
    Order,
    PortfolioState,
    RiskAction,
    RiskDecision,
    RiskEvaluation,
    Side,
)
from yquant.core.storage import SQLiteStorage


def test_sqlite_storage_full_roundtrip(tmp_path):
    db_file = tmp_path / "test_yquant.db"
    store = SQLiteStorage(db_path=db_file)
    assert store.get_schema_version() == 1

    # Save & reload account state across fresh SQLiteStorage handle.
    state = PortfolioState(
        account_id="us_paper_1",
        profile_name="us_small_cash",
        settled_cash=9500.0,
        initial_cash=10000.0,
    )
    store.save_account(state)

    store_reloaded = SQLiteStorage(db_path=db_file)
    loaded = store_reloaded.load_account("us_paper_1")
    assert loaded is not None
    assert loaded.settled_cash == pytest.approx(9500.0)
    assert len(store_reloaded.list_accounts()) == 1

    # Orders, fills, risk evaluations, and HITL approvals.
    asset = AssetId.parse("us:AAPL")
    order = Order(account_id="us_paper_1", asset=asset, side=Side.BUY, qty=5.0, reference_price=200.0)
    store_reloaded.save_order(order)
    assert len(store_reloaded.list_orders("us_paper_1")) == 1

    fill = Fill(
        order_id=order.order_id,
        account_id="us_paper_1",
        asset=asset,
        side=Side.BUY,
        qty=5.0,
        price=200.1,
        gross_amount=1000.5,
        net_cash_delta=-1000.5,
        trade_date=date(2026, 2, 2),
        settle_date=date(2026, 2, 3),
    )
    store_reloaded.save_fill(fill)
    assert len(store_reloaded.list_fills("us_paper_1")) == 1

    evaluation = RiskEvaluation(
        order_id=order.order_id,
        asset=asset,
        side=Side.BUY,
        final_action=RiskAction.REQUIRE_APPROVAL,
        allowed=False,
        original_qty=5.0,
        approved_qty=5.0,
        decisions=[
            RiskDecision(
                allowed=False,
                action=RiskAction.REQUIRE_APPROVAL,
                rule_name="human_approval",
                reason_code="HITL_REQUIRED",
                message="Order requires human approval.",
            )
        ],
    )
    store_reloaded.save_risk_evaluation("us_paper_1", evaluation)
    assert len(store_reloaded.list_risk_evaluations("us_paper_1")) == 1

    req = ApprovalRequest(account_id="us_paper_1", order=order, risk_evaluation=evaluation)
    store_reloaded.save_approval_request(req)
    pending = store_reloaded.list_approval_requests("us_paper_1", ApprovalStatus.PENDING)
    assert len(pending) == 1
    assert store_reloaded.load_approval_request(req.approval_id) is not None

    # NAV snapshots & experiment trials.
    store_reloaded.save_nav_snapshot(
        NAVSnapshot(
            account_id="us_paper_1",
            trade_date=date(2026, 2, 2),
            equity=10050.0,
            cash=9050.0,
            settled_cash=9050.0,
            market_value=1000.0,
        )
    )
    assert len(store_reloaded.list_nav_snapshots("us_paper_1")) == 1

    count1 = store_reloaded.record_experiment_trial(
        ExperimentTrial(experiment_key="snap1:us_small_cash", strategy_name="sma_cross", sharpe_ratio=1.2)
    )
    count2 = store_reloaded.record_experiment_trial(
        ExperimentTrial(experiment_key="snap1:us_small_cash", strategy_name="sma_cross", sharpe_ratio=1.4)
    )
    assert count1 == 1
    assert count2 == 2
    assert store_reloaded.count_experiment_trials("snap1:us_small_cash") == 2
