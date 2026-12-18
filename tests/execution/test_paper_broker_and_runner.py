# tests/execution/test_paper_broker_and_runner.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Unit and parity tests for SQLite PaperBroker, ExecutionRunner, and BacktestEngine."""

from __future__ import annotations

from datetime import date, datetime, timezone

import pytest

from yquant.core.exceptions import ExecutionError
from yquant.core.models import ApprovalStatus, AssetId, BacktestConfig, Bar, FillPolicy, OrderStatus
from yquant.core.storage import SQLiteStorage
from yquant.data import MarketDataPanel, build_synthetic_panel
from yquant.engine.backtest import BacktestEngine
from yquant.execution import ExecutionRunner, PaperBroker
from yquant.profiles.base import add_business_days
from yquant.profiles.us import USSmallCashProfile
from yquant.risk import RiskConfig
from yquant.strategy import Strategy
from yquant.strategy.builtins import SMACrossStrategy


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


class BuyOneOnFirstDayStrategy(Strategy):
    """Emits a single 1-share buy signal on 2025-01-06 close."""

    name = "buy_one_on_first_day"

    def on_bar(self, ctx):
        if ctx.trade_date == date(2025, 1, 6):
            ctx.buy(1, reason="day1 close signal")


def _two_session_panel() -> MarketDataPanel:
    """Build the canonical two-session synthetic fixture from Roadmap Sprint 1 Task 1."""
    asset = AssetId.parse("us:TEST")
    bars = [
        Bar(
            asset=asset,
            ts=datetime(2025, 1, 6, 21, 0, tzinfo=timezone.utc),
            trade_date=date(2025, 1, 6),
            open=100.0,
            high=101.0,
            low=99.0,
            close=100.0,
            volume=10_000.0,
            prev_close=100.0,
        ),
        Bar(
            asset=asset,
            ts=datetime(2025, 1, 7, 21, 0, tzinfo=timezone.utc),
            trade_date=date(2025, 1, 7),
            open=110.0,
            high=112.0,
            low=107.0,
            close=108.0,
            volume=10_000.0,
            prev_close=100.0,
        ),
    ]
    return MarketDataPanel({asset: bars}, snapshot_id="sprint1_two_session")


def _zero_cost_us_profile() -> USSmallCashProfile:
    return USSmallCashProfile(
        commission_per_share=0.0,
        min_commission=0.0,
        sec_fee_rate=0.0,
        finra_taf_per_share=0.0,
        slippage_bps=0.0,
    )


def test_sprint1_two_session_next_open_parity_restart_and_idempotency(tmp_path):
    """Backtest and Paper must both buy 1 share at Day 2 open ($110) and end at $890 cash / $998 equity."""
    panel = _two_session_panel()
    zero_profile = _zero_cost_us_profile()
    d1, d2 = date(2025, 1, 6), date(2025, 1, 7)

    # 1. Backtest reference path (default FillPolicy.NEXT_OPEN).
    bt_cfg = BacktestConfig(
        profile_name=zero_profile.name,
        initial_cash=1000.0,
        fill_policy=FillPolicy.NEXT_OPEN,
        max_position_weight=1.0,
        min_cash_buffer_pct=0.0,
        fee_multiplier=0.0,
        slippage_multiplier=0.0,
    )
    bt = BacktestEngine().run(BuyOneOnFirstDayStrategy(), panel, config=bt_cfg, profile=zero_profile)
    assert len(bt.fills) == 1
    assert bt.fills[0].trade_date == d2
    assert bt.fills[0].price == pytest.approx(110.0)
    assert bt.equity_curve[-1].settled_cash == pytest.approx(890.0)
    assert bt.equity_curve[-1].equity == pytest.approx(998.0)

    # 2. Paper path (default FillPolicy.NEXT_OPEN) with restart between signal and open.
    db_path = tmp_path / "sprint1_parity.db"
    store1 = SQLiteStorage(db_path=db_path)
    broker1 = PaperBroker.create_account(
        "parity_us",
        profile=zero_profile,
        initial_cash=1000.0,
        storage=store1,
    )
    risk_cfg = RiskConfig(max_position_weight=1.0, min_cash_buffer_pct=0.0)
    runner1 = ExecutionRunner(
        broker1,
        risk_config=risk_cfg,
        fee_multiplier=0.0,
        slippage_multiplier=0.0,
    )

    # Session 1 (Day 1 close $100): emits signal, queues pending intent, NO fill yet.
    s1 = runner1.step(BuyOneOnFirstDayStrategy(), panel, as_of=d1)
    assert s1.fill_policy == FillPolicy.NEXT_OPEN
    assert s1.intents_emitted == 1
    assert s1.pending_intents_queued == 1
    assert s1.pending_intents_executed == 0
    assert s1.fills == []
    assert s1.skipped_duplicate is False
    assert s1.settled_cash == pytest.approx(1000.0)
    assert s1.equity == pytest.approx(1000.0)

    # Duplicate Session 1 call must be an idempotent no-op.
    s1_dup = runner1.step(BuyOneOnFirstDayStrategy(), panel, as_of=d1)
    assert s1_dup.skipped_duplicate is True
    assert s1_dup.fills == []
    assert s1_dup.pending_intents_queued == 1

    # Full process restart between Day 1 close signal and Day 2 open fill.
    store2 = SQLiteStorage(db_path=db_path)
    broker2 = PaperBroker(account_id="parity_us", storage=store2, profile=zero_profile)
    exec_state_before_d2 = broker2.get_execution_state()
    assert exec_state_before_d2.last_processed_date == d1
    assert len(exec_state_before_d2.pending_intents) == 1
    assert exec_state_before_d2.pending_intents_signal_date == d1

    runner2 = ExecutionRunner(
        broker2,
        risk_config=risk_cfg,
        fee_multiplier=0.0,
        slippage_multiplier=0.0,
    )
    s2 = runner2.step(BuyOneOnFirstDayStrategy(), panel, as_of=d2)
    assert s2.skipped_duplicate is False
    assert s2.pending_intents_executed == 1
    assert s2.pending_intents_queued == 0
    assert len(s2.fills) == 1
    assert s2.fills[0].trade_date == d2
    assert s2.fills[0].price == pytest.approx(110.0)
    assert s2.settled_cash == pytest.approx(890.0)
    assert s2.market_value == pytest.approx(108.0)
    assert s2.equity == pytest.approx(998.0)

    # Repeat Session 2 immediately and after another full restart: still exactly ONE fill.
    s2_dup_same = runner2.step(BuyOneOnFirstDayStrategy(), panel, as_of=d2)
    assert s2_dup_same.skipped_duplicate is True
    assert s2_dup_same.fills == []

    store3 = SQLiteStorage(db_path=db_path)
    broker3 = PaperBroker(account_id="parity_us", storage=store3, profile=zero_profile)
    runner3 = ExecutionRunner(
        broker3,
        risk_config=risk_cfg,
        fee_multiplier=0.0,
        slippage_multiplier=0.0,
    )
    s2_dup_restart = runner3.step(BuyOneOnFirstDayStrategy(), panel, as_of=d2)
    assert s2_dup_restart.skipped_duplicate is True
    assert s2_dup_restart.fills == []
    assert len(broker3.list_fills()) == 1
    assert broker3.get_state().settled_cash == pytest.approx(890.0)
    assert broker3.get_state().equity == pytest.approx(998.0)

    # Stepping backward earlier than replay cursor must be rejected explicitly.
    with pytest.raises(ExecutionError, match="backward"):
        runner3.step(BuyOneOnFirstDayStrategy(), panel, as_of=d1)

    # Exact parity check against BacktestEngine.
    assert s2.settled_cash == pytest.approx(bt.equity_curve[-1].settled_cash)
    assert s2.equity == pytest.approx(bt.equity_curve[-1].equity)
    assert broker3.list_fills()[0].price == pytest.approx(bt.fills[0].price)
    assert broker3.list_fills()[0].trade_date == bt.fills[0].trade_date


def test_sprint1_two_session_same_close_parity(tmp_path):
    """When explicitly configured for SAME_CLOSE, Backtest and Paper both end at $900 cash / $1,008 equity."""
    panel = _two_session_panel()
    zero_profile = _zero_cost_us_profile()
    d1, d2 = date(2025, 1, 6), date(2025, 1, 7)

    bt_cfg = BacktestConfig(
        profile_name=zero_profile.name,
        initial_cash=1000.0,
        fill_policy=FillPolicy.SAME_CLOSE,
        max_position_weight=1.0,
        min_cash_buffer_pct=0.0,
        fee_multiplier=0.0,
        slippage_multiplier=0.0,
    )
    bt = BacktestEngine().run(BuyOneOnFirstDayStrategy(), panel, config=bt_cfg, profile=zero_profile)

    store = SQLiteStorage(db_path=tmp_path / "same_close.db")
    broker = PaperBroker.create_account(
        "same_close_us",
        profile=zero_profile,
        initial_cash=1000.0,
        storage=store,
    )
    runner = ExecutionRunner(
        broker,
        risk_config=RiskConfig(max_position_weight=1.0, min_cash_buffer_pct=0.0),
        fill_policy=FillPolicy.SAME_CLOSE,
        fee_multiplier=0.0,
        slippage_multiplier=0.0,
    )
    s1 = runner.step(BuyOneOnFirstDayStrategy(), panel, as_of=d1)
    s2 = runner.step(BuyOneOnFirstDayStrategy(), panel, as_of=d2)

    assert len(s1.fills) == 1
    assert s1.fills[0].price == pytest.approx(100.0)
    assert s2.fills == []
    assert bt.equity_curve[-1].settled_cash == pytest.approx(900.0)
    assert bt.equity_curve[-1].equity == pytest.approx(1008.0)
    assert s2.settled_cash == pytest.approx(bt.equity_curve[-1].settled_cash)
    assert s2.equity == pytest.approx(bt.equity_curve[-1].equity)


@pytest.mark.parametrize(
    ("profile_name", "symbol", "initial_cash"),
    [
        ("us_small_cash", "us:AAPL", 10_000.0),
        ("cn_ashare_t1", "cn:600519", 300_000.0),
        ("hk_lot", "hk:00700", 200_000.0),
    ],
)
def test_sprint1_multi_session_cross_market_parity(tmp_path, profile_name, symbol, initial_cash):
    """Multi-session daily replay with real fees, slippage, lots, and T+1 rules matches BacktestEngine."""
    panel = build_synthetic_panel(
        [symbol],
        start_date="2025-01-02",
        end_date="2025-04-30",
        regime="trend_cycles",
        seed=42,
    )
    bt_cfg = BacktestConfig(
        profile_name=profile_name,
        initial_cash=initial_cash,
        fill_policy=FillPolicy.NEXT_OPEN,
        max_position_weight=0.8,
        min_cash_buffer_pct=0.02,
    )
    bt = BacktestEngine().run(
        SMACrossStrategy(fast=5, slow=12, target_weight=0.8),
        panel,
        config=bt_cfg,
    )
    assert len(bt.fills) >= 2

    db_path = tmp_path / f"parity_{profile_name}.db"
    store = SQLiteStorage(db_path=db_path)
    PaperBroker.create_account(
        f"acct_{profile_name}",
        profile=profile_name,
        initial_cash=initial_cash,
        storage=store,
    )
    risk_cfg = RiskConfig(
        max_position_weight=bt_cfg.max_position_weight,
        min_cash_buffer_pct=bt_cfg.min_cash_buffer_pct,
        max_drawdown_kill_switch_pct=bt_cfg.max_drawdown_kill_switch_pct,
        daily_loss_limit_pct=bt_cfg.daily_loss_limit_pct,
        duplicate_cooldown_seconds=60,
    )

    # Replay every trading session day-by-day, simulating periodic process restarts.
    for idx, td in enumerate(panel.dates):
        if idx % 7 == 0:
            store = SQLiteStorage(db_path=db_path)
        broker = PaperBroker(account_id=f"acct_{profile_name}", storage=store)
        runner = ExecutionRunner(broker, risk_config=risk_cfg, fill_policy=FillPolicy.NEXT_OPEN)
        runner.step(SMACrossStrategy(fast=5, slow=12, target_weight=0.8), panel, as_of=td)

    final_broker = PaperBroker(account_id=f"acct_{profile_name}", storage=SQLiteStorage(db_path=db_path))
    paper_fills = list(reversed(final_broker.list_fills(limit=500)))
    paper_navs = final_broker.storage.list_nav_snapshots(f"acct_{profile_name}")

    assert len(paper_fills) == len(bt.fills)
    for pf, bf in zip(paper_fills, bt.fills):
        assert pf.trade_date == bf.trade_date
        assert pf.settle_date == bf.settle_date
        assert pf.side == bf.side
        assert pf.qty == pytest.approx(bf.qty, rel=1e-6, abs=1e-6)
        assert pf.price == pytest.approx(bf.price, rel=1e-6, abs=1e-6)
        assert pf.commission == pytest.approx(bf.commission, rel=1e-6, abs=1e-6)
        assert pf.tax == pytest.approx(bf.tax, rel=1e-6, abs=1e-6)
        assert pf.regulatory_fee == pytest.approx(bf.regulatory_fee, rel=1e-6, abs=1e-6)
        assert pf.net_cash_delta == pytest.approx(bf.net_cash_delta, rel=1e-5, abs=1e-4)

    assert len(paper_navs) == len(bt.equity_curve)
    for pn, bn in zip(paper_navs, bt.equity_curve):
        assert pn.trade_date == bn.trade_date
        assert pn.settled_cash == pytest.approx(bn.settled_cash, abs=1e-3)
        assert pn.market_value == pytest.approx(bn.market_value, abs=1e-3)
        assert pn.equity == pytest.approx(bn.equity, abs=1e-3)


def test_sprint1_paper_step_atomic_rollback_on_crash(tmp_path, monkeypatch):
    """A crash late in Day 2 step must roll back orders, fills, account, and cursor atomically."""
    panel = _two_session_panel()
    zero_profile = _zero_cost_us_profile()
    d1, d2 = date(2025, 1, 6), date(2025, 1, 7)

    db_path = tmp_path / "atomic_rollback.db"
    store = SQLiteStorage(db_path=db_path)
    broker = PaperBroker.create_account(
        "atomic_us",
        profile=zero_profile,
        initial_cash=1000.0,
        storage=store,
    )
    risk_cfg = RiskConfig(max_position_weight=1.0, min_cash_buffer_pct=0.0)
    runner = ExecutionRunner(
        broker,
        risk_config=risk_cfg,
        fee_multiplier=0.0,
        slippage_multiplier=0.0,
    )
    runner.step(BuyOneOnFirstDayStrategy(), panel, as_of=d1)

    # Inject a failure AFTER order/fill persistence when writing the EOD NAV snapshot.
    def _boom(_snapshot):
        raise RuntimeError("simulated power loss during EOD NAV write")

    monkeypatch.setattr(store, "save_nav_snapshot", _boom)
    with pytest.raises(RuntimeError, match="simulated power loss"):
        runner.step(BuyOneOnFirstDayStrategy(), panel, as_of=d2)

    # Both in-memory state and freshly reloaded SQLite state must reflect Day 1 with zero partial Day 2 writes.
    assert broker.get_state().settled_cash == pytest.approx(1000.0)
    assert broker.get_state().positions == {}

    reloaded_store = SQLiteStorage(db_path=db_path)
    reloaded_broker = PaperBroker(account_id="atomic_us", storage=reloaded_store, profile=zero_profile)
    assert reloaded_broker.list_fills() == []
    assert reloaded_broker.list_orders() == []
    assert reloaded_broker.get_state().settled_cash == pytest.approx(1000.0)
    assert reloaded_broker.get_state().positions == {}
    exec_state = reloaded_broker.get_execution_state()
    assert exec_state.last_processed_date == d1
    assert len(exec_state.pending_intents) == 1

    # Retrying Day 2 cleanly after recovery produces exactly one fill and exact final balances.
    recovered_runner = ExecutionRunner(
        reloaded_broker,
        risk_config=risk_cfg,
        fee_multiplier=0.0,
        slippage_multiplier=0.0,
    )
    s2 = recovered_runner.step(BuyOneOnFirstDayStrategy(), panel, as_of=d2)
    assert len(s2.fills) == 1
    assert len(reloaded_broker.list_fills()) == 1
    assert s2.settled_cash == pytest.approx(890.0)
    assert s2.equity == pytest.approx(998.0)


def test_paper_broker_restart_persistence_and_hitl_approval_flow(tmp_path):
    """End-to-end NEXT_OPEN HITL approval, restarts, exit, and US T+1 settlement."""
    db_path = tmp_path / "paper_test.db"
    store = SQLiteStorage(db_path=db_path)
    panel = build_synthetic_panel(["us:AAPL"], start_date="2025-01-02", end_date="2025-03-31")

    broker = PaperBroker.create_account(
        "us_live_sim", profile="us_small_cash", initial_cash=10_000.0, storage=store
    )
    hitl_risk = RiskConfig(
        max_position_weight=0.6,
        min_cash_buffer_pct=0.0,
        require_human_approval=True,
        approval_notional_threshold=100.0,
    )
    runner = ExecutionRunner(broker, risk_config=hitl_risk)

    # Day 0 close: strategy emits intent -> persisted as pending intent for Day 1 open.
    d0, d1, d2, d3 = panel.dates[-4], panel.dates[-3], panel.dates[-2], panel.dates[-1]
    s0 = runner.step(AlwaysBuyHalfStrategy(), panel, as_of=d0)
    assert s0.fills == []
    assert s0.pending_intents_queued == 1
    assert s0.settled_cash == pytest.approx(10_000.0)

    # Day 1 open: HITL pauses order in PENDING_APPROVAL without touching cash/positions.
    s1 = runner.step(AlwaysBuyHalfStrategy(), panel, as_of=d1)
    assert len(s1.fills) == 0
    assert len(s1.pending_approvals) == 1
    assert s1.settled_cash == pytest.approx(10_000.0)

    approval_id = s1.pending_approvals[0].approval_id

    # Simulate process restart with brand-new SQLiteStorage + PaperBroker handles.
    reloaded_store = SQLiteStorage(db_path=db_path)
    reloaded_broker = PaperBroker(account_id="us_live_sim", storage=reloaded_store)
    assert len(reloaded_broker.pending_approvals()) == 1

    # Explicitly approve as human using d1 bar -> executes fill at d1.open & updates SQLite.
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
    expected_open_fill = reloaded_broker.profile.execution_price(fill.side, bar_d1.open)
    assert fill.price == pytest.approx(expected_open_fill)
    assert reloaded_broker.get_state().positions["us:AAPL"].qty == pytest.approx(fill.qty)

    # Next trading day: exit intent queued on d2 close, executed on d3 open -> proceeds in US T+1 unsettled cash.
    auto_runner = ExecutionRunner(
        reloaded_broker,
        risk_config=RiskConfig(max_position_weight=1.0, min_cash_buffer_pct=0.0),
    )
    s2 = auto_runner.step(ExitAllStrategy(), panel, as_of=d2)
    assert s2.pending_intents_queued == 1
    s3 = auto_runner.step(ExitAllStrategy(), panel, as_of=d3)
    assert len(s3.fills) == 1
    assert s3.unsettled_cash > 0.0

    # Roll to next business day -> T+1 settlement matures into settled_cash.
    reloaded_broker.roll_day(add_business_days(d3, 1))
    final_state = reloaded_broker.get_state()
    assert final_state.unsettled_cash == pytest.approx(0.0)
    assert final_state.settled_cash > 9000.0


def test_paper_broker_hitl_reject_leaves_account_untouched(tmp_path):
    """Rejecting a queued HITL order (tested under SAME_CLOSE) leaves account cash untouched."""
    store = SQLiteStorage(db_path=tmp_path / "reject.db")
    panel = build_synthetic_panel(["us:AAPL"], start_date="2025-01-02", end_date="2025-02-28")
    broker = PaperBroker.create_account("rej1", initial_cash=5000.0, storage=store)
    runner = ExecutionRunner(
        broker,
        risk_config=RiskConfig(max_position_weight=1.0, require_human_approval=True),
        fill_policy=FillPolicy.SAME_CLOSE,
    )
    summary = runner.step(AlwaysBuyHalfStrategy(), panel)
    req_id = summary.pending_approvals[0].approval_id
    rejected = broker.reject_request(req_id, decided_by="bob", note="too risky")
    assert rejected.status == ApprovalStatus.REJECTED
    assert rejected.order.status == OrderStatus.REJECTED
    assert broker.get_state().settled_cash == pytest.approx(5000.0)
    assert broker.pending_approvals() == []


def test_sprint1_operator_approval_exact_match_expiry_and_stale_reprice(tmp_path):
    """Operator channel verifies exact account/qty, blocks expired tickets, and reprices stale ones."""
    from datetime import timedelta

    panel = _two_session_panel()
    zero_profile = _zero_cost_us_profile()
    d1, d2 = date(2025, 1, 6), date(2025, 1, 7)

    store = SQLiteStorage(db_path=tmp_path / "operator_auth.db")
    broker = PaperBroker.create_account(
        "op_acct", profile=zero_profile, initial_cash=1000.0, storage=store
    )
    runner = ExecutionRunner(
        broker,
        risk_config=RiskConfig(
            max_position_weight=1.0,
            min_cash_buffer_pct=0.0,
            require_human_approval=True,
        ),
        fee_multiplier=0.0,
        slippage_multiplier=0.0,
    )
    runner.step(BuyOneOnFirstDayStrategy(), panel, as_of=d1)
    s2 = runner.step(BuyOneOnFirstDayStrategy(), panel, as_of=d2)
    assert len(s2.pending_approvals) == 1
    req = s2.pending_approvals[0]
    assert req.expires_at is not None
    assert req.expected_qty == pytest.approx(1.0)

    # 1. Exact account / quantity verification blocks mismatched operator parameters.
    with pytest.raises(ExecutionError, match="account mismatch"):
        broker.approve_request(
            req.approval_id,
            expected_account_id="wrong_acct",
            reference_bar=panel.bars_on(d2)[panel.assets[0]],
        )
    with pytest.raises(ExecutionError, match="qty mismatch"):
        broker.approve_request(
            req.approval_id,
            expected_qty=5.0,
            reference_bar=panel.bars_on(d2)[panel.assets[0]],
        )

    # 2. Stale/expired ticket without reprice_if_stale fails closed and marks EXPIRED.
    after_expiry = req.expires_at + timedelta(seconds=60)
    with pytest.raises(ExecutionError, match="expired"):
        broker.approve_request(
            req.approval_id,
            decided_by="alice",
            operator_channel="cli",
            reference_bar=panel.bars_on(d2)[panel.assets[0]],
            now=after_expiry,
        )
    expired = store.load_approval_request(req.approval_id)
    assert expired is not None and expired.status == ApprovalStatus.EXPIRED
    assert broker.get_state().settled_cash == pytest.approx(1000.0)

    # 3. Queue a second ticket and authorize after expiry WITH reprice_if_stale=True at fresh price $120.
    fresh_req = broker.queue_for_approval(req.order, req.risk_evaluation, ttl_seconds=60)
    fresh_bar = Bar(
        asset=panel.assets[0],
        ts=datetime(2025, 1, 8, 21, 0, tzinfo=timezone.utc),
        trade_date=date(2025, 1, 8),
        open=120.0,
        high=121.0,
        low=119.0,
        close=120.0,
        volume=10_000.0,
    )
    approved, fill = broker.approve_request(
        fresh_req.approval_id,
        decided_by="alice",
        operator_channel="cli",
        expected_account_id="op_acct",
        expected_qty=1.0,
        reference_bar=fresh_bar,
        risk_config=RiskConfig(max_position_weight=1.0, min_cash_buffer_pct=0.0),
        fee_multiplier=0.0,
        slippage_multiplier=0.0,
        reprice_if_stale=True,
        now=fresh_req.expires_at + timedelta(seconds=120),
    )
    assert approved.status == ApprovalStatus.APPROVED
    assert approved.operator_channel == "cli"
    assert fill.price == pytest.approx(120.0)
    assert broker.get_state().settled_cash == pytest.approx(880.0)
