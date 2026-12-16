# tests/risk/test_ledger_and_risk_gate.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Unit tests for shared PortfolioLedger, OrderPlanner, and HardRiskGate."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from yquant.core.models import (
    AssetId,
    Bar,
    DayTradeRecord,
    Fill,
    Order,
    OrderIntent,
    RiskAction,
    Side,
)
from yquant.profiles import get_profile
from yquant.risk import HardRiskGate, OrderPlanner, PortfolioLedger, RiskConfig


def test_us_small_cash_t1_settlement_and_gfv_guard():
    prof = get_profile("us_small_cash")
    ledger = PortfolioLedger.create(account_id="us1", profile=prof, initial_cash=1000.0)
    aapl = AssetId.parse("us:AAPL")
    msft = AssetId.parse("us:MSFT")
    d1 = date(2026, 1, 5)  # Monday
    d2 = date(2026, 1, 6)  # Tuesday

    ledger.roll_trading_day(d1)
    # Buy $900 of AAPL using settled cash.
    ledger.apply_fill(
        Fill(
            order_id="o1",
            asset=aapl,
            side=Side.BUY,
            qty=9.0,
            price=100.0,
            gross_amount=900.0,
            net_cash_delta=-900.0,
            trade_date=d1,
            settle_date=d2,
        )
    )
    assert ledger.state.settled_cash == pytest.approx(100.0)

    # Sell all AAPL on d1 -> proceeds go to unsettled_lots until d2.
    ledger.apply_fill(
        Fill(
            order_id="o2",
            asset=aapl,
            side=Side.SELL,
            qty=9.0,
            price=100.0,
            gross_amount=900.0,
            net_cash_delta=900.0,
            trade_date=d1,
            settle_date=d2,
        )
    )
    assert ledger.state.settled_cash == pytest.approx(100.0)
    assert ledger.state.unsettled_cash == pytest.approx(900.0)

    # Attempting to buy $500 of MSFT on d1 gets trimmed to settled cash (~$100) to avoid GFV.
    gate = HardRiskGate(RiskConfig(max_position_weight=1.0, min_cash_buffer_pct=0.0))
    buy_msft = Order(asset=msft, side=Side.BUY, qty=5.0, reference_price=100.0, trade_date=d1)
    ev = gate.evaluate(buy_msft, state=ledger.state, profile=prof, trade_date=d1, ledger=ledger)
    assert ev.final_action == RiskAction.ADJUST
    assert ev.approved_qty < 1.01
    assert any(d.reason_code == "US_GFV_TRIMMED" for d in ev.decisions)

    # Next trading day d2: proceeds settle and full $500 buy is approved!
    ledger.roll_trading_day(d2)
    assert ledger.state.settled_cash == pytest.approx(1000.0)
    assert ledger.state.unsettled_cash == pytest.approx(0.0)
    ev2 = gate.evaluate(buy_msft, state=ledger.state, profile=prof, trade_date=d2, ledger=ledger)
    assert ev2.final_action == RiskAction.APPROVE
    assert ev2.approved_qty == pytest.approx(5.0)


def test_cn_ashare_t1_share_lock_blocks_same_day_sell_then_unlocks():
    prof = get_profile("cn_ashare_t1")
    ledger = PortfolioLedger.create(account_id="cn1", profile=prof, initial_cash=100_000.0)
    maotai = AssetId.parse("cn:600519")
    d1, d2 = date(2026, 1, 5), date(2026, 1, 6)

    ledger.roll_trading_day(d1)
    ledger.apply_fill(
        Fill(
            order_id="o1",
            asset=maotai,
            side=Side.BUY,
            qty=200.0,
            price=100.0,
            gross_amount=20_000.0,
            commission=5.0,
            net_cash_delta=-20_005.0,
            trade_date=d1,
            settle_date=d2,
        )
    )
    assert ledger.state.positions[maotai.canonical].locked_qty == 200.0
    assert ledger.state.positions[maotai.canonical].sellable_qty == 0.0

    gate = HardRiskGate(RiskConfig(max_position_weight=1.0, min_cash_buffer_pct=0.0))
    sell_same_day = Order(asset=maotai, side=Side.SELL, qty=200.0, reference_price=102.0, trade_date=d1)
    ev = gate.evaluate(sell_same_day, state=ledger.state, profile=prof, trade_date=d1, ledger=ledger)
    assert ev.allowed is False
    assert any(d.reason_code == "CN_T1_LOCK" for d in ev.decisions)

    # Next trading day unlocks shares for sale.
    ledger.roll_trading_day(d2)
    assert ledger.state.positions[maotai.canonical].sellable_qty == 200.0
    ev_next = gate.evaluate(sell_same_day, state=ledger.state, profile=prof, trade_date=d2, ledger=ledger)
    assert ev_next.allowed is True
    assert ev_next.approved_qty == 200.0


def test_us_margin_pdt_blocks_fourth_day_trade_under_25k():
    prof = get_profile("us_margin_pdt")
    ledger = PortfolioLedger.create(account_id="pdt1", profile=prof, initial_cash=10_000.0)
    nvda = AssetId.parse("us:NVDA")
    d1 = date(2026, 1, 8)  # Thursday
    # Seed 3 prior day trades within the rolling 5-business-day window.
    ledger.state.day_trades = [
        DayTradeRecord(asset=nvda, trade_date=date(2026, 1, 5), qty=1.0),
        DayTradeRecord(asset=nvda, trade_date=date(2026, 1, 6), qty=1.0),
        DayTradeRecord(asset=nvda, trade_date=date(2026, 1, 7), qty=1.0),
    ]
    ledger.roll_trading_day(d1)
    ledger.apply_fill(
        Fill(
            order_id="o_buy",
            asset=nvda,
            side=Side.BUY,
            qty=10.0,
            price=100.0,
            gross_amount=1000.0,
            net_cash_delta=-1000.0,
            trade_date=d1,
            settle_date=d1,
        )
    )
    gate = HardRiskGate(RiskConfig(max_position_weight=1.0, min_cash_buffer_pct=0.0))
    sell_today = Order(asset=nvda, side=Side.SELL, qty=10.0, reference_price=105.0, trade_date=d1)
    ev = gate.evaluate(sell_today, state=ledger.state, profile=prof, trade_date=d1, ledger=ledger)
    assert ev.allowed is False
    assert any(d.reason_code == "US_PDT_LIMIT" for d in ev.decisions)


def test_drawdown_kill_switch_blocks_buys_but_permits_exits():
    prof = get_profile("us_small_cash")
    ledger = PortfolioLedger.create(account_id="ks1", profile=prof, initial_cash=10_000.0)
    aapl = AssetId.parse("us:AAPL")
    ledger.roll_trading_day(date(2026, 1, 5))
    ledger.apply_fill(
        Fill(
            order_id="o1",
            asset=aapl,
            side=Side.BUY,
            qty=50.0,
            price=100.0,
            gross_amount=5000.0,
            net_cash_delta=-5000.0,
            trade_date=date(2026, 1, 5),
            settle_date=date(2026, 1, 6),
        )
    )
    # Mark AAPL down sharply so account drops 25% (> 20% kill switch).
    ledger.mark_to_market({aapl: 50.0}, date(2026, 1, 6))
    assert ledger.state.drawdown_pct >= 0.20

    gate = HardRiskGate(RiskConfig(max_drawdown_kill_switch_pct=0.20, max_position_weight=1.0))
    buy_ord = Order(asset=aapl, side=Side.BUY, qty=5.0, reference_price=50.0)
    sell_ord = Order(asset=aapl, side=Side.SELL, qty=50.0, reference_price=50.0)

    ev_buy = gate.evaluate(buy_ord, state=ledger.state, profile=prof)
    ev_sell = gate.evaluate(sell_ord, state=ledger.state, profile=prof)
    assert ev_buy.allowed is False
    assert any(d.reason_code == "DRAWDOWN_KILL_SWITCH" for d in ev_buy.decisions)
    assert ev_sell.allowed is True


def test_max_position_weight_duplicate_guard_and_hitl_approval():
    prof = get_profile("us_small_cash")
    ledger = PortfolioLedger.create(account_id="hitl1", profile=prof, initial_cash=10_000.0)
    aapl = AssetId.parse("us:AAPL")
    now = datetime(2026, 2, 2, 15, 0, tzinfo=timezone.utc)

    # Max position weight 25% trims a $5000 buy down to ~$2500 (25 shares @ $100), then HITL pauses it.
    gate = HardRiskGate(
        RiskConfig(
            max_position_weight=0.25,
            min_cash_buffer_pct=0.0,
            duplicate_cooldown_seconds=300,
            require_human_approval=True,
            approval_notional_threshold=1000.0,
        )
    )
    big_buy = Order(asset=aapl, side=Side.BUY, qty=50.0, reference_price=100.0, created_at=now)
    ev = gate.evaluate(big_buy, state=ledger.state, profile=prof, now=now)
    assert ev.final_action == RiskAction.REQUIRE_APPROVAL
    assert ev.allowed is False
    assert ev.approved_qty == pytest.approx(25.0)

    # Duplicate order within 300s is rejected outright.
    dup = Order(asset=aapl, side=Side.BUY, qty=5.0, reference_price=100.0, created_at=now)
    ev_dup = gate.evaluate(
        dup,
        state=ledger.state,
        profile=prof,
        recent_orders=[Order(asset=aapl, side=Side.BUY, qty=5.0, created_at=now - timedelta(seconds=60))],
        now=now,
    )
    assert ev_dup.final_action == RiskAction.REJECT
    assert any(d.reason_code == "DUPLICATE_ORDER_COOLDOWN" for d in ev_dup.decisions)


def test_order_planner_emits_sells_before_buys():
    prof = get_profile("us_small_cash")
    ledger = PortfolioLedger.create(account_id="plan1", profile=prof, initial_cash=10_000.0)
    aapl = AssetId.parse("us:AAPL")
    msft = AssetId.parse("us:MSFT")
    ledger.roll_trading_day(date(2026, 1, 5))
    ledger.apply_fill(
        Fill(
            order_id="o1",
            asset=aapl,
            side=Side.BUY,
            qty=50.0,
            price=100.0,
            gross_amount=5000.0,
            net_cash_delta=-5000.0,
            trade_date=date(2026, 1, 5),
            settle_date=date(2026, 1, 6),
        )
    )
    planner = OrderPlanner()
    orders = planner.plan(
        [
            OrderIntent.target_weight(msft, 0.4, reason="rotate in"),
            OrderIntent.sell_all(aapl, reason="rotate out"),
        ],
        state=ledger.state,
        prices={aapl: 100.0, msft: 200.0},
        profile=prof,
    )
    assert len(orders) == 2
    assert orders[0].side == Side.SELL and orders[0].asset == aapl
    assert orders[1].side == Side.BUY and orders[1].asset == msft


def test_cn_limit_up_blocked_in_risk_gate():
    prof = get_profile("cn_ashare_t1")
    ledger = PortfolioLedger.create(account_id="cn_lim", profile=prof, initial_cash=50_000.0)
    maotai = AssetId.parse("cn:600519")
    locked_bar = Bar(
        asset=maotai,
        ts=datetime(2026, 1, 6, 7, 0, tzinfo=timezone.utc),
        trade_date=date(2026, 1, 6),
        open=110.0,
        high=110.0,
        low=110.0,
        close=110.0,
        prev_close=100.0,
    )
    gate = HardRiskGate(RiskConfig(max_position_weight=1.0, min_cash_buffer_pct=0.0))
    buy_ord = Order(asset=maotai, side=Side.BUY, qty=100.0, reference_price=110.0)
    ev = gate.evaluate(buy_ord, state=ledger.state, profile=prof, bar=locked_bar)
    assert ev.allowed is False
    assert any(d.reason_code == "CN_LIMIT_UP" for d in ev.decisions)
