# tests/data/test_yquoter_fundamentals_and_sector_risk.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Tests for Yquoter company profiles, bitemporal PIT financials, and MaxIndustryWeightRule."""

from __future__ import annotations

from datetime import date, datetime, timezone

import pandas as pd
import pytest

from yquant.core.models import (
    AssetId,
    BacktestConfig,
    Bar,
    CompanyProfile,
    Fill,
    FinancialRecord,
    Order,
    RiskAction,
    Side,
)
from yquant.data import MarketDataPanel, SnapshotStore, YquoterDataFeed, build_synthetic_panel
from yquant.engine import BacktestEngine
from yquant.profiles import get_profile
from yquant.risk import HardRiskGate, PortfolioLedger, RiskConfig
from yquant.strategy import Strategy


def _mk_bar(asset: AssetId, td: date, px: float) -> Bar:
    return Bar(
        asset=asset,
        ts=datetime(td.year, td.month, td.day, 21, 0, tzinfo=timezone.utc),
        trade_date=td,
        open=px,
        high=px * 1.01,
        low=px * 0.99,
        close=px,
        volume=100_000,
        amount=px * 100_000,
    )


def test_pit_financials_strictly_gated_by_available_at_not_report_date():
    aapl = AssetId.parse("us:AAPL")
    bars = [
        _mk_bar(aapl, date(2025, 4, 10), 200.0),
        _mk_bar(aapl, date(2025, 5, 5), 215.0),
    ]
    # Report period ends 2025-03-31, disclosed publicly on 2025-05-01.
    fin = FinancialRecord(
        asset=aapl,
        report_type="LRB",
        report_date=date(2025, 3, 31),
        available_at=datetime(2025, 5, 1, 23, 59, 59, tzinfo=timezone.utc),
        revenue=95_000_000_000.0,
        net_income=24_000_000_000.0,
        eps=1.55,
    )
    prof = CompanyProfile(asset=aapl, name="Apple Inc.", industry="Technology")
    panel = MarketDataPanel(
        {aapl: bars},
        profiles_by_asset={aapl: prof},
        financials_by_asset={aapl: [fin]},
    )

    pit_before = panel.pit_view(date(2025, 4, 10))
    assert pit_before.financials() == []
    assert pit_before.profile_info() is not None
    assert pit_before.profile_info().industry == "Technology"

    pit_after = panel.pit_view(date(2025, 5, 5))
    assert len(pit_after.financials(report_type="LRB")) == 1
    assert pit_after.financials()[0].net_income == pytest.approx(24_000_000_000.0)


def test_max_industry_weight_rule_caps_combined_peer_sector_exposure():
    prof = get_profile("us_small_cash")
    ledger = PortfolioLedger.create(account_id="sec1", profile=prof, initial_cash=10_000.0)
    aapl = AssetId.parse("us:AAPL")
    msft = AssetId.parse("us:MSFT")
    jpm = AssetId.parse("us:JPM")
    ind_map = {
        aapl.canonical: "Technology",
        msft.canonical: "Technology",
        jpm.canonical: "Financials",
    }

    # Buy $3,500 of AAPL (35% of equity, Technology).
    ledger.roll_trading_day(date(2026, 1, 5))
    ledger.apply_fill(
        Fill(
            order_id="o1",
            asset=aapl,
            side=Side.BUY,
            qty=35.0,
            price=100.0,
            gross_amount=3500.0,
            net_cash_delta=-3500.0,
            trade_date=date(2026, 1, 5),
            settle_date=date(2026, 1, 6),
        )
    )

    # Cap any single industry at 45% -> buying $3,000 of MSFT (also Tech) must trim to $1,000 (10 shares)!
    gate = HardRiskGate(
        RiskConfig(
            max_position_weight=0.50,
            max_industry_weight=0.45,
            min_cash_buffer_pct=0.0,
        )
    )
    buy_msft = Order(asset=msft, side=Side.BUY, qty=30.0, reference_price=100.0)
    ev_tech = gate.evaluate(buy_msft, state=ledger.state, profile=prof, industry_map=ind_map)
    assert ev_tech.allowed is True
    assert ev_tech.final_action == RiskAction.ADJUST
    assert ev_tech.approved_qty == pytest.approx(10.0)
    assert any(d.reason_code == "MAX_INDUSTRY_WEIGHT_TRIMMED" for d in ev_tech.decisions)

    # Buying $3,000 of JPM (Financials) is completely unaffected by Technology exposure!
    buy_jpm = Order(asset=jpm, side=Side.BUY, qty=30.0, reference_price=100.0)
    ev_fin = gate.evaluate(buy_jpm, state=ledger.state, profile=prof, industry_map=ind_map)
    assert ev_fin.final_action == RiskAction.APPROVE
    assert ev_fin.approved_qty == pytest.approx(30.0)


def test_snapshot_store_persists_profiles_and_pit_financials(tmp_path):
    panel = build_synthetic_panel(
        ["us:AAPL", "us:MSFT"],
        start_date="2024-01-02",
        end_date="2024-09-30",
        include_profile=True,
        include_financials=True,
    )
    store = SnapshotStore(root_dir=tmp_path / "snaps")
    store.save(panel, snapshot_id="fund_snap")
    loaded = store.load("fund_snap", verify_checksum=True)
    assert loaded.profile_for("us:AAPL").industry == "Technology"
    assert len(loaded.financials_for("us:AAPL")) >= 1


def test_strategy_context_fundamental_helpers_in_backtest():
    class FundamentalCheckStrat(Strategy):
        name = "fund_check"

        def on_bar(self, ctx):
            fin = ctx.latest_financial("us:AAPL")
            if fin is not None and (fin.net_income or 0.0) > 0 and ctx.industry("us:AAPL") == "Technology":
                if not ctx.has_position("us:AAPL"):
                    ctx.target_weight(0.4, "us:AAPL", reason="profitable tech")
                if not ctx.has_position("us:MSFT"):
                    ctx.target_weight(0.4, "us:MSFT", reason="second tech peer")

    panel = build_synthetic_panel(["us:AAPL", "us:MSFT"], start_date="2024-01-02", end_date="2024-09-30")
    res = BacktestEngine().run(
        FundamentalCheckStrat(),
        panel,
        config=BacktestConfig(
            profile_name="us_small_cash",
            initial_cash=10_000.0,
            max_position_weight=0.50,
            max_industry_weight=0.50,
        ),
    )
    # Combined Tech exposure was capped at 50%, so second peer buy was trimmed or rejected.
    assert any(
        d.reason_code in {"MAX_INDUSTRY_WEIGHT_TRIMMED", "MAX_INDUSTRY_WEIGHT"}
        for ev in res.risk_evaluations
        for d in ev.decisions
    )


def test_yquoter_feed_parses_profile_financials_and_conservative_lag(monkeypatch):
    class FakeStock:
        def __init__(self, market: str, code: str, loader=None) -> None:
            self.market = market
            self.code = code

        def get_history(self, **kwargs):
            df = pd.DataFrame(
                {
                    "date": ["2025-01-02", "2025-01-03"],
                    "open": [100.0, 101.0],
                    "high": [102.0, 103.0],
                    "low": [99.0, 100.0],
                    "close": [101.0, 102.0],
                    "vol": [500_000, 600_000],
                }
            )
            df.attrs["source"] = "yfinance"
            return df

        def get_profile(self):
            df = pd.DataFrame(
                [{"CODE": "NVDA", "NAME": "NVIDIA Corp.", "INDUSTRY": "Semiconductors", "EXCHANGE": "NASDAQ"}]
            )
            df.attrs["source"] = "yfinance"
            return df

        def get_financials(self, **kwargs):
            df = pd.DataFrame(
                [
                    {
                        "report_date": "2024-12-31",
                        "Revenues": 35_000_000_000.0,
                        "NetIncomeLoss": 19_000_000_000.0,
                        "EarningsPerShareBasic": 0.78,
                    }
                ]
            )
            df.attrs["source"] = "sec_edgar"
            return df

    import yquoter

    monkeypatch.setattr(yquoter, "Stock", FakeStock)
    panel = YquoterDataFeed().load_panel(
        ["us:NVDA"],
        start_date="2025-01-02",
        end_date="2025-01-03",
        include_profile=True,
        include_financials=True,
    )
    assert panel.profile_for("us:NVDA").industry == "Semiconductors"
    fins = panel.financials_for("us:NVDA")
    assert len(fins) == 1
    assert fins[0].disclosure_is_estimated is True
    assert fins[0].available_at.date() == date(2025, 2, 14)  # report_date + 45d conservative lag


def test_strict_pit_excludes_estimated_fundamentals_and_freezes_as_of_hash():
    """Appending post-cutoff bars, revised filings, and estimated financials keeps evidence_sha256 identical."""
    from yquant.core.models import FilingEvent

    aapl = AssetId.parse("us:AAPL")
    base_bars = [
        _mk_bar(aapl, date(2025, 5, 2), 200.0),
        _mk_bar(aapl, date(2025, 6, 30), 215.0),
    ]
    orig_filing = FilingEvent(
        asset=aapl,
        form_type="10-Q",
        report_date=date(2025, 3, 31),
        available_at=datetime(2025, 5, 1, 23, 59, 59, tzinfo=timezone.utc),
        accession_number="0001-25-001",
        title="Q1 10-Q Original",
    )
    dated_fin = FinancialRecord(
        asset=aapl,
        report_type="LRB",
        report_date=date(2025, 3, 31),
        available_at=datetime(2025, 5, 1, 23, 59, 59, tzinfo=timezone.utc),
        disclosure_is_estimated=False,
        revenue=95_000_000_000.0,
        eps=1.55,
    )
    estimated_fin = FinancialRecord(
        asset=aapl,
        report_type="LRB",
        report_date=date(2024, 12, 31),
        available_at=datetime(2025, 2, 14, 23, 59, 59, tzinfo=timezone.utc),
        disclosure_is_estimated=True,
        revenue=120_000_000_000.0,
        eps=2.10,
    )
    panel_before = MarketDataPanel(
        {aapl: base_bars},
        filings_by_asset={aapl: [orig_filing]},
        financials_by_asset={aapl: [estimated_fin, dated_fin]},
        snapshot_id="snap_v1",
    )

    # Strict PIT hides estimated fundamentals; beginner mode shows them with an explicit warning.
    assert len(panel_before.pit_view(date(2025, 6, 30), strict_pit=True).financials()) == 1
    assert len(panel_before.pit_view(date(2025, 6, 30), strict_pit=False).financials()) == 2

    beginner_summary = panel_before.market_summary(as_of=date(2025, 6, 30), strict_pit=False)
    assert len(beginner_summary["assets"]["us:AAPL"]["recent_financials"]) == 2
    assert len(beginner_summary["warnings"]) == 1

    strict_before = panel_before.market_summary(as_of=date(2025, 6, 30), strict_pit=True)
    assert len(strict_before["assets"]["us:AAPL"]["recent_financials"]) == 1
    assert strict_before["excluded_estimated_financials"] == 1
    assert strict_before["warnings"] == []

    # Append future July/August bars, a revised 10-Q/A filing, and a post-cutoff financial record.
    extended_bars = base_bars + [
        _mk_bar(aapl, date(2025, 7, 15), 240.0),
        _mk_bar(aapl, date(2025, 8, 15), 260.0),
    ]
    revised_filing = FilingEvent(
        asset=aapl,
        form_type="10-Q/A",
        report_date=date(2025, 3, 31),
        available_at=datetime(2025, 8, 10, 23, 59, 59, tzinfo=timezone.utc),
        accession_number="0001-25-002",
        title="Q1 10-Q Amended Restatement",
    )
    future_fin = FinancialRecord(
        asset=aapl,
        report_type="LRB",
        report_date=date(2025, 6, 30),
        available_at=datetime(2025, 8, 1, 23, 59, 59, tzinfo=timezone.utc),
        disclosure_is_estimated=False,
        revenue=99_000_000_000.0,
        eps=1.62,
    )
    panel_after = MarketDataPanel(
        {aapl: extended_bars},
        filings_by_asset={aapl: [orig_filing, revised_filing]},
        financials_by_asset={aapl: [estimated_fin, dated_fin, future_fin]},
        snapshot_id="snap_v2_extended",
    )

    strict_after = panel_after.market_summary(as_of=date(2025, 6, 30), strict_pit=True)
    assert strict_after["evidence_sha256"] == strict_before["evidence_sha256"]
    assert strict_after["end_date"] == "2025-06-30"
    assert strict_after["assets"]["us:AAPL"]["end_close"] == pytest.approx(215.0)
    assert len(strict_after["assets"]["us:AAPL"]["recent_filings"]) == 1
    assert strict_after["assets"]["us:AAPL"]["recent_filings"][0]["form_type"] == "10-Q"
