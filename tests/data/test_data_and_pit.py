# tests/data/test_data_and_pit.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Unit tests for MarketDataPanel alignment, bitemporal PIT slicing, snapshots, and Yquoter adapter."""

from __future__ import annotations

from datetime import date, datetime, timezone

import pandas as pd
import pytest

from yquant.core.exceptions import DataError
from yquant.core.models import AssetId, Bar, FilingEvent, PriceBasis, Timeframe
from yquant.data import (
    MarketDataPanel,
    SnapshotStore,
    YquoterDataFeed,
    build_synthetic_panel,
)


def _bar(asset: AssetId, td: date, close: float) -> Bar:
    return Bar(
        asset=asset,
        ts=datetime(td.year, td.month, td.day, 21, 0, tzinfo=timezone.utc),
        trade_date=td,
        open=close,
        high=close * 1.01,
        low=close * 0.99,
        close=close,
        volume=100_000,
        amount=close * 100_000,
        data_source="unit_test",
    )


def test_pit_view_blocks_future_bars_and_unfiled_reports():
    aapl = AssetId.parse("us:AAPL")
    bars = [
        _bar(aapl, date(2025, 4, 1), 200.0),
        _bar(aapl, date(2025, 4, 15), 205.0),
        _bar(aapl, date(2025, 5, 2), 220.0),
    ]
    # Q1 ends 2025-03-31, but SEC 10-Q is only filed on 2025-05-01!
    filing = FilingEvent(
        asset=aapl,
        form_type="10-Q",
        report_date=date(2025, 3, 31),
        available_at=datetime(2025, 5, 1, 23, 59, 59, tzinfo=timezone.utc),
        title="Q1 10-Q",
    )
    panel = MarketDataPanel({aapl: bars}, filings_by_asset={aapl: [filing]})

    # On 2025-04-15: cannot see 2025-05-02 bar OR the unfiled 10-Q even though report_date passed.
    pit_mid = panel.pit_view(date(2025, 4, 15))
    hist = pit_mid.history()
    assert list(hist["date"]) == [date(2025, 4, 1), date(2025, 4, 15)]
    assert pit_mid.filings() == []

    # On 2025-05-02: both the new bar and the filed 10-Q become visible.
    pit_after = panel.pit_view(date(2025, 5, 2))
    assert len(pit_after.history()) == 3
    assert len(pit_after.filings(form_types=["10-Q"])) == 1


def test_multi_asset_alignment_marks_missing_day_non_tradable():
    a = AssetId.parse("us:AAPL")
    b = AssetId.parse("us:NVDA")
    d1, d2, d3 = date(2025, 1, 2), date(2025, 1, 3), date(2025, 1, 6)
    panel = MarketDataPanel(
        {
            a: [_bar(a, d1, 100.0), _bar(a, d2, 102.0), _bar(a, d3, 105.0)],
            b: [_bar(b, d1, 50.0), _bar(b, d3, 55.0)],  # Missing/suspended on d2
        }
    )
    bars_d2 = panel.bars_on(d2)
    assert bars_d2[a].is_tradable is True
    assert bars_d2[b].is_tradable is False
    assert bars_d2[b].close == pytest.approx(50.0)


def test_snapshot_store_roundtrip_and_tamper_detection(tmp_path):
    panel = build_synthetic_panel(
        ["us:AAPL", "us:MSFT"], start_date="2025-01-02", end_date="2025-04-30"
    )
    store = SnapshotStore(root_dir=tmp_path / "snaps")
    manifest = store.save(panel, snapshot_id="us_duo_test")
    assert manifest.sha256 != ""
    assert manifest.bar_count > 0

    reloaded = store.load("us_duo_test")
    assert reloaded.snapshot_id == "us_duo_test"
    assert [a.canonical for a in reloaded.assets] == ["us:AAPL", "us:MSFT"]
    assert len(reloaded.dates) == len(panel.dates)
    assert len(store.list_snapshots()) == 1

    # Tampering with bars.csv must fail checksum verification.
    bars_file = tmp_path / "snaps" / "us_duo_test" / "bars.csv"
    bars_file.write_text(bars_file.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with pytest.raises(DataError, match="Checksum mismatch"):
        store.load("us_duo_test", verify_checksum=True)


def test_yquoter_data_feed_adapter_preserves_provenance(monkeypatch):
    class FakeStock:
        def __init__(self, market: str, code: str, loader=None) -> None:
            self.market = market
            self.code = code

        def get_history(self, **kwargs):
            df = pd.DataFrame(
                {
                    "date": ["2025-01-02", "2025-01-03"],
                    "open": [100.0, 102.0],
                    "high": [103.0, 105.0],
                    "low": [99.0, 101.0],
                    "close": [102.0, 104.0],
                    "vol": [1_000_000, 1_200_000],
                    "amount": [102_000_000.0, 124_800_000.0],
                }
            )
            df.attrs["source"] = "alpaca"
            return df

        def get_filings(self, **kwargs):
            df = pd.DataFrame(
                {
                    "filing_date": ["2025-01-03"],
                    "report_date": ["2024-12-31"],
                    "form_type": ["10-K"],
                    "accession_number": ["0001-25-0001"],
                    "title": ["FY24 10-K"],
                    "url": ["https://sec.gov/10k"],
                }
            )
            df.attrs["source"] = "sec_edgar"
            return df

    import yquoter

    monkeypatch.setattr(yquoter, "Stock", FakeStock)
    feed = YquoterDataFeed()
    panel = feed.load_panel(
        ["us:AAPL"],
        start_date="2025-01-02",
        end_date="2025-01-03",
        timeframe=Timeframe.D1,
        fqt=1,
        include_filings=True,
    )
    assert panel.price_basis == PriceBasis.FORWARD_ADJUSTED
    assert panel.data_sources["us:AAPL"] == "alpaca"
    assert len(panel.filings_for("us:AAPL")) == 1
    assert panel.bars_for("us:AAPL")[1].prev_close == pytest.approx(102.0)


def test_snapshot_store_immutability_provenance_and_versioning(tmp_path):
    """Snapshots reject conflicting overwrites, record full provenance, and support versioning."""
    a = AssetId.parse("us:AAPL")
    b = AssetId.parse("us:MSFT")
    d1, d2, d3 = date(2025, 1, 2), date(2025, 1, 3), date(2025, 1, 6)
    panel_v1 = MarketDataPanel(
        {
            a: [_bar(a, d1, 100.0), _bar(a, d2, 102.0), _bar(a, d3, 104.0)],
            b: [_bar(b, d1, 200.0), _bar(b, d3, 206.0)],  # 1 coverage gap on d2
        },
        price_basis=PriceBasis.RAW,
    )
    store = SnapshotStore(root_dir=tmp_path / "immutable_snaps")
    m1 = store.save(panel_v1, snapshot_id="pinned_bundle")
    assert m1.trading_calendar == "XNYS"
    assert m1.currencies == {"us:AAPL": "USD", "us:MSFT": "USD"}
    assert m1.units["price"] == "quote_currency_per_share"
    assert m1.coverage_gaps == {"us:AAPL": 0, "us:MSFT": 1}
    assert m1.signal_price_basis == PriceBasis.RAW
    assert m1.execution_price_basis == PriceBasis.RAW
    assert "yquant" in m1.library_versions and "yquoter" in m1.library_versions

    # Saving identical content under the same snapshot_id is an idempotent no-op.
    m1_repeat = store.save(panel_v1, snapshot_id="pinned_bundle")
    assert m1_repeat.snapshot_id == m1.snapshot_id
    assert m1_repeat.sha256 == m1.sha256

    # Saving different content under an existing snapshot_id must be rejected by default.
    panel_v2 = MarketDataPanel(
        {
            a: [_bar(a, d1, 100.0), _bar(a, d2, 102.0), _bar(a, d3, 109.0)],
            b: [_bar(b, d1, 200.0), _bar(b, d3, 206.0)],
        },
        price_basis=PriceBasis.RAW,
    )
    with pytest.raises(DataError, match="immutable"):
        store.save(panel_v2, snapshot_id="pinned_bundle")

    # Opting into on_conflict="version" assigns a new content-addressed ID and preserves original.
    m2 = store.save(panel_v2, snapshot_id="pinned_bundle", on_conflict="version")
    assert m2.snapshot_id.startswith("pinned_bundle_")
    assert m2.snapshot_id != m1.snapshot_id
    assert m2.sha256 != m1.sha256
    assert store.load("pinned_bundle").bars_for(a)[-1].close == pytest.approx(104.0)
    assert store.load(m2.snapshot_id).bars_for(a)[-1].close == pytest.approx(109.0)


def test_offline_split_and_dividend_applied_once_across_backtest_and_paper(tmp_path):
    """A 2-for-1 split doubles shares and a cash dividend credits cash exactly once on both engines."""
    from yquant.core.models import BacktestConfig, CorporateAction, CorporateActionType
    from yquant.core.storage import SQLiteStorage
    from yquant.engine.backtest import BacktestEngine
    from yquant.execution import ExecutionRunner, PaperBroker
    from yquant.profiles.us import USSmallCashProfile
    from yquant.risk import RiskConfig
    from yquant.strategy import Strategy

    class BuyTenOnDay1(Strategy):
        name = "buy_ten_day1"

        def on_bar(self, ctx):
            if ctx.trade_date == date(2025, 1, 6):
                ctx.buy(10, reason="open raw 10-share position")

    asset = AssetId.parse("us:SPLIT")
    d1, d2, d3, d4 = date(2025, 1, 6), date(2025, 1, 7), date(2025, 1, 8), date(2025, 1, 9)
    # Day 1 close $100 -> signal; Day 2 open $100 -> buy 10 shares ($1,000 cash left out of $2,000).
    # Day 3 ex-split 2-for-1: shares become 20, raw price halves to $50.
    # Day 4 ex-dividend $1.50/share: 20 * $1.50 = +$30 cash, raw price $49.
    bars = [
        Bar(
            asset=asset,
            ts=datetime(2025, 1, 6, 21, 0, tzinfo=timezone.utc),
            trade_date=d1,
            open=100,
            high=100,
            low=100,
            close=100,
            volume=1000,
            price_basis=PriceBasis.RAW,
        ),
        Bar(
            asset=asset,
            ts=datetime(2025, 1, 7, 21, 0, tzinfo=timezone.utc),
            trade_date=d2,
            open=100,
            high=100,
            low=100,
            close=100,
            volume=1000,
            price_basis=PriceBasis.RAW,
        ),
        Bar(
            asset=asset,
            ts=datetime(2025, 1, 8, 21, 0, tzinfo=timezone.utc),
            trade_date=d3,
            open=50,
            high=50,
            low=50,
            close=50,
            volume=2000,
            price_basis=PriceBasis.RAW,
        ),
        Bar(
            asset=asset,
            ts=datetime(2025, 1, 9, 21, 0, tzinfo=timezone.utc),
            trade_date=d4,
            open=49,
            high=49,
            low=49,
            close=49,
            volume=2000,
            price_basis=PriceBasis.RAW,
        ),
    ]
    actions = [
        CorporateAction(
            action_id="ca_split_2for1",
            asset=asset,
            action_type=CorporateActionType.SPLIT,
            ex_date=d3,
            split_ratio=2.0,
        ),
        CorporateAction(
            action_id="ca_div_150",
            asset=asset,
            action_type=CorporateActionType.CASH_DIVIDEND,
            ex_date=d4,
            cash_amount=1.5,
        ),
    ]
    raw_panel = MarketDataPanel(
        {asset: bars},
        corporate_actions_by_asset={asset: actions},
        price_basis=PriceBasis.RAW,
    )
    # Round-trip through immutable SnapshotStore to confirm corporate actions survive offline replay.
    snap_store = SnapshotStore(root_dir=tmp_path / "ca_snaps")
    manifest = snap_store.save(raw_panel, snapshot_id="ca_bundle")
    assert manifest.corporate_action_count == 2
    panel = snap_store.load("ca_bundle")

    zero_prof = USSmallCashProfile(
        commission_per_share=0.0,
        min_commission=0.0,
        sec_fee_rate=0.0,
        finra_taf_per_share=0.0,
        slippage_bps=0.0,
    )
    bt = BacktestEngine().run(
        BuyTenOnDay1(),
        panel,
        config=BacktestConfig(
            initial_cash=2000.0,
            max_position_weight=1.0,
            min_cash_buffer_pct=0.0,
            fee_multiplier=0.0,
            slippage_multiplier=0.0,
        ),
        profile=zero_prof,
    )
    # Expected final state: 20 shares @ $49 = $980 MV; cash = $2,000 - $1,000 + $30 = $1,030; equity = $2,010.
    assert bt.equity_curve[-1].settled_cash == pytest.approx(1030.0)
    assert bt.equity_curve[-1].market_value == pytest.approx(980.0)
    assert bt.equity_curve[-1].equity == pytest.approx(2010.0)

    # Paper path with restart before every session AND duplicate step on ex-dates: applied EXACTLY once.
    db_path = tmp_path / "ca_paper.db"
    PaperBroker.create_account(
        "ca_acct", profile=zero_prof, initial_cash=2000.0, storage=SQLiteStorage(db_path=db_path)
    )
    risk_cfg = RiskConfig(max_position_weight=1.0, min_cash_buffer_pct=0.0)
    for td in panel.dates:
        broker = PaperBroker(account_id="ca_acct", storage=SQLiteStorage(db_path=db_path), profile=zero_prof)
        runner = ExecutionRunner(broker, risk_config=risk_cfg, fee_multiplier=0.0, slippage_multiplier=0.0)
        runner.step(BuyTenOnDay1(), panel, as_of=td)
        # Repeat same ex-date step to verify split & dividend cannot be applied twice.
        dup = runner.step(BuyTenOnDay1(), panel, as_of=td)
        assert dup.skipped_duplicate is True

    final_broker = PaperBroker(account_id="ca_acct", storage=SQLiteStorage(db_path=db_path), profile=zero_prof)
    final_state = final_broker.get_state()
    assert final_state.positions["us:SPLIT"].qty == pytest.approx(20.0)
    assert final_state.positions["us:SPLIT"].avg_cost == pytest.approx(50.0)
    assert final_state.settled_cash == pytest.approx(1030.0)
    assert final_state.equity == pytest.approx(2010.0)
    assert final_state.applied_corporate_actions == ["ca_split_2for1", "ca_div_150"]
