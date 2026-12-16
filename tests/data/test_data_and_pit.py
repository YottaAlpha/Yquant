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
