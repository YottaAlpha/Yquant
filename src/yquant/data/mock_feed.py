# yquant/data/mock_feed.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Deterministic offline DataFeed for unit tests, tutorials, and multi-agent evals."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import math
from typing import Dict, List, Optional, Sequence, Union

import numpy as np

from yquant.core.models import (
    AssetId,
    Bar,
    CompanyProfile,
    FilingEvent,
    FinancialRecord,
    PriceBasis,
    Timeframe,
)
from yquant.data.base import DataFeed
from yquant.data.panel import MarketDataPanel


def generate_business_dates(start: date, end: date) -> List[date]:
    """Generate Mon–Fri calendar dates in ``[start, end]``."""
    dates: List[date] = []
    cur = start
    while cur <= end:
        if cur.weekday() < 5:
            dates.append(cur)
        cur += timedelta(days=1)
    return dates


_MOCK_INDUSTRIES = {
    "AAPL": ("Apple Inc.", "Technology"),
    "MSFT": ("Microsoft Corp.", "Technology"),
    "NVDA": ("NVIDIA Corp.", "Semiconductors"),
    "AMZN": ("Amazon.com Inc.", "Consumer Discretionary"),
    "JPM": ("JPMorgan Chase", "Financials"),
    "600519": ("Kweichow Moutai", "Consumer Staples"),
    "300750": ("CATL", "Industrials"),
    "00700": ("Tencent Holdings", "Technology"),
}


def build_synthetic_panel(
    assets: Sequence[Union[str, AssetId]] = ("us:AAPL",),
    *,
    start_date: str = "2024-01-02",
    end_date: str = "2025-12-31",
    regime: str = "trend_cycles",
    seed: int = 42,
    include_filings: bool = True,
    include_profile: bool = True,
    include_financials: bool = True,
    default_market: str = "us",
) -> MarketDataPanel:
    """Build a deterministic multi-regime synthetic :class:`MarketDataPanel`.

    Supported regimes:
    - ``"trend_cycles"``: clean alternating medium-term waves + mild upward drift.
    - ``"steady_bull"``: strong steady uptrend (hard for naive strategies to beat Buy & Hold).
    - ``"mean_revert"``: oscillating range-bound sine wave + noise.
    - ``"single_outlier"``: flat/choppy series with one massive single-week spike.
    - ``"crash_recovery"``: bull run followed by sharp -35% drawdown and partial recovery.
    """
    start = date.fromisoformat(start_date)
    end = date.fromisoformat(end_date)
    dates = generate_business_dates(start, end)
    n = len(dates)

    rng = np.random.default_rng(seed)
    bars_by_asset: Dict[AssetId, List[Bar]] = {}
    filings_by_asset: Dict[AssetId, List[FilingEvent]] = {}
    profiles_by_asset: Dict[AssetId, CompanyProfile] = {}
    financials_by_asset: Dict[AssetId, List[FinancialRecord]] = {}

    for idx, raw in enumerate(assets):
        asset = AssetId.parse(raw, default_market=default_market)
        base_price = 100.0 + idx * 35.0
        closes = np.zeros(n, dtype=np.float64)
        closes[0] = base_price

        for t in range(1, n):
            noise = float(rng.normal(0.0, 0.008))
            if regime == "steady_bull":
                drift = 0.0012 + 0.0002 * idx
                ret = drift + noise
            elif regime == "mean_revert":
                wave = 0.015 * math.sin(2.0 * math.pi * t / 18.0 + idx)
                ret = wave - 0.004 * math.sin(2.0 * math.pi * (t - 1) / 18.0 + idx) + noise * 0.5
            elif regime == "single_outlier":
                ret = float(rng.normal(0.0, 0.004))
                if n // 2 <= t < n // 2 + 5:
                    ret = 0.075  # One concentrated +43% surge week
            elif regime == "crash_recovery":
                if t < n // 3:
                    ret = 0.0015 + noise
                elif t < int(n * 0.55):
                    ret = -0.006 + noise
                else:
                    ret = 0.001 + noise
            else:  # "trend_cycles"
                cycle = 0.0022 * math.sin(2.0 * math.pi * t / 90.0 + idx * 0.9)
                drift = 0.00045
                ret = drift + cycle + noise
            closes[t] = max(2.0, closes[t - 1] * (1.0 + ret))

        asset_bars: List[Bar] = []
        for t, td in enumerate(dates):
            c = round(float(closes[t]), 4)
            prev_c = round(float(closes[t - 1]), 4) if t > 0 else c
            # Slight open gap from prev_close for realistic next_open fill testing.
            o = round(prev_c * (1.0 + float(rng.normal(0.0, 0.002))), 4) if t > 0 else c
            h = round(max(o, c) * (1.0 + abs(float(rng.normal(0.004, 0.003)))), 4)
            low_p = round(max(0.5, min(o, c) * (1.0 - abs(float(rng.normal(0.004, 0.003))))), 4)
            vol = round(float(rng.uniform(500_000, 2_500_000)), 0)
            asset_bars.append(
                Bar(
                    asset=asset,
                    ts=datetime(td.year, td.month, td.day, 21, 0, tzinfo=timezone.utc),
                    trade_date=td,
                    timeframe=Timeframe.D1,
                    open=o,
                    high=h,
                    low=low_p,
                    close=c,
                    volume=vol,
                    amount=round(c * vol, 2),
                    prev_close=prev_c if t > 0 else None,
                    is_tradable=True,
                    price_basis=PriceBasis.FORWARD_ADJUSTED,
                    data_source="mock",
                )
            )
        bars_by_asset[asset] = asset_bars

        if include_filings:
            # Quarterly filings disclosed 30 calendar days AFTER fiscal quarter end.
            events: List[FilingEvent] = []
            for q_idx in range(1, max(2, n // 60)):
                rep_i = min(n - 1, q_idx * 60)
                rep_date = dates[rep_i]
                filing_date = rep_date + timedelta(days=30)
                if filing_date <= end:
                    events.append(
                        FilingEvent(
                            asset=asset,
                            form_type="10-K" if q_idx % 4 == 0 else "10-Q",
                            report_date=rep_date,
                            available_at=datetime(
                                filing_date.year,
                                filing_date.month,
                                filing_date.day,
                                23,
                                59,
                                59,
                                tzinfo=timezone.utc,
                            ),
                            accession_number=f"000000-{asset.code}-Q{q_idx}",
                            title=f"{asset.code} Quarterly Report Q{q_idx}",
                            url=f"https://www.sec.gov/Archives/mock/{asset.code}/Q{q_idx}.htm",
                            data_source="mock_sec",
                        )
                    )
            filings_by_asset[asset] = events

        if include_profile:
            cname, ind = _MOCK_INDUSTRIES.get(asset.code, (asset.code, "Technology"))
            profiles_by_asset[asset] = CompanyProfile(
                asset=asset,
                name=cname,
                industry=ind,
                sector=ind,
                exchange="NASDAQ" if asset.market == "us" else ("SSE" if asset.market == "cn" else "HKEX"),
                data_source="mock",
            )

        if include_financials:
            fin_records: List[FinancialRecord] = []
            for q_idx in range(1, max(2, n // 60)):
                rep_i = min(n - 1, q_idx * 60)
                rep_date = dates[rep_i]
                avail_date = rep_date + timedelta(days=30)
                if avail_date <= end:
                    rev = round(10_000_000_000.0 * (1.0 + 0.06 * q_idx + 0.02 * idx), 2)
                    ni = round(rev * 0.22, 2)
                    fin_records.append(
                        FinancialRecord(
                            asset=asset,
                            report_type="LRB",
                            report_date=rep_date,
                            available_at=datetime(
                                avail_date.year,
                                avail_date.month,
                                avail_date.day,
                                23,
                                59,
                                59,
                                tzinfo=timezone.utc,
                            ),
                            revenue=rev,
                            net_income=ni,
                            eps=round(1.2 + 0.15 * q_idx, 2),
                            operating_cash_flow=round(ni * 1.15, 2),
                            data_source="mock_sec",
                        )
                    )
            financials_by_asset[asset] = fin_records

    return MarketDataPanel(
        bars_by_asset,
        filings_by_asset=filings_by_asset,
        profiles_by_asset=profiles_by_asset,
        financials_by_asset=financials_by_asset,
        timeframe=Timeframe.D1,
        price_basis=PriceBasis.FORWARD_ADJUSTED,
    )


class MockDataFeed(DataFeed):
    """Deterministic offline :class:`DataFeed` backed by synthetic or preloaded panels."""

    def __init__(
        self,
        *,
        regime: str = "trend_cycles",
        seed: int = 42,
        preloaded_panel: Optional[MarketDataPanel] = None,
    ) -> None:
        self.regime = regime
        self.seed = seed
        self._preloaded = preloaded_panel

    def load_panel(
        self,
        assets: Sequence[Union[str, AssetId]],
        start_date: str,
        end_date: Optional[str] = None,
        *,
        timeframe: Timeframe = Timeframe.D1,
        fqt: int = 1,
        include_filings: bool = False,
        include_profile: bool = False,
        include_financials: bool = False,
        default_market: str = "us",
    ) -> MarketDataPanel:
        if self._preloaded is not None:
            return self._preloaded.slice_dates(
                date.fromisoformat(start_date),
                date.fromisoformat(end_date) if end_date else None,
            )
        return build_synthetic_panel(
            assets=assets,
            start_date=start_date,
            end_date=end_date or "2025-12-31",
            regime=self.regime,
            seed=self.seed,
            include_filings=include_filings,
            include_profile=include_profile or True,
            include_financials=include_financials or True,
            default_market=default_market,
        )

    def get_latest_bars(
        self,
        assets: Sequence[Union[str, AssetId]],
        *,
        default_market: str = "us",
    ) -> Dict[AssetId, Bar]:
        panel = self._preloaded or build_synthetic_panel(
            assets=assets,
            start_date="2025-10-01",
            end_date="2025-12-31",
            regime=self.regime,
            seed=self.seed,
            default_market=default_market,
        )
        return panel.bars_on(panel.end_date)
