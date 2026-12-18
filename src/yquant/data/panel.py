# yquant/data/panel.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Multi-asset aligned :class:`MarketDataPanel` and strict point-in-time :class:`PITView`."""

from __future__ import annotations

from bisect import bisect_right
from datetime import date, datetime, timezone
import hashlib
import json
import math
from typing import Any, Dict, List, Optional, Sequence, Union

import numpy as np
import pandas as pd

from yquant.core.exceptions import DataError
from yquant.core.models import (
    AssetId,
    Bar,
    CompanyProfile,
    CorporateAction,
    FilingEvent,
    FinancialRecord,
    PriceBasis,
    Timeframe,
)

_MARKET_CURRENCY: Dict[str, str] = {"us": "USD", "cn": "CNY", "hk": "HKD"}
_MARKET_CALENDAR: Dict[str, str] = {"us": "XNYS", "cn": "XSHG", "hk": "XHKG"}


def _infer_trading_calendar(assets: Sequence[AssetId]) -> str:
    markets = sorted({a.market for a in assets})
    if len(markets) == 1:
        return _MARKET_CALENDAR.get(markets[0], "observed_union")
    return "multi_market"


def _bars_to_dataframe(bars: Sequence[Bar]) -> pd.DataFrame:
    """Convert an ordered sequence of :class:`Bar` objects into a standardized DataFrame."""
    if not bars:
        return pd.DataFrame(
            columns=[
                "date",
                "ts",
                "open",
                "high",
                "low",
                "close",
                "volume",
                "amount",
                "prev_close",
                "is_tradable",
            ]
        )
    rows = [
        {
            "date": b.trade_date,
            "ts": b.ts,
            "open": b.open,
            "high": b.high,
            "low": b.low,
            "close": b.close,
            "volume": b.volume,
            "amount": b.amount,
            "prev_close": b.prev_close,
            "is_tradable": b.is_tradable,
        }
        for b in bars
    ]
    return pd.DataFrame(rows)


class MarketDataPanel:
    """Immutable, aligned multi-asset historical dataset with bitemporal filings.

    Missing trading days on an asset when peer assets trade are filled with
    carry-forward reference close prices strictly marked ``is_tradable=False``
    so mark-to-market accounting remains continuous while order execution never
    fills on suspended days.
    """

    def __init__(
        self,
        bars_by_asset: Dict[AssetId, List[Bar]],
        *,
        filings_by_asset: Optional[Dict[AssetId, List[FilingEvent]]] = None,
        profiles_by_asset: Optional[Dict[AssetId, CompanyProfile]] = None,
        financials_by_asset: Optional[Dict[AssetId, List[FinancialRecord]]] = None,
        corporate_actions_by_asset: Optional[Dict[AssetId, List[CorporateAction]]] = None,
        timeframe: Timeframe = Timeframe.D1,
        price_basis: PriceBasis = PriceBasis.FORWARD_ADJUSTED,
        data_sources: Optional[Dict[str, str]] = None,
        currencies: Optional[Dict[str, str]] = None,
        trading_calendar: Optional[str] = None,
        snapshot_id: Optional[str] = None,
    ) -> None:
        if not bars_by_asset:
            raise DataError("MarketDataPanel requires at least one asset with bar data.")

        self.timeframe = timeframe
        self.price_basis = price_basis
        self.snapshot_id = snapshot_id
        self.assets: List[AssetId] = sorted(bars_by_asset.keys(), key=lambda a: a.canonical)
        self.data_sources: Dict[str, str] = dict(data_sources or {})
        self.currencies: Dict[str, str] = dict(currencies or {})
        for asset in self.assets:
            self.currencies.setdefault(asset.canonical, _MARKET_CURRENCY.get(asset.market, "USD"))
        self.trading_calendar: str = trading_calendar or _infer_trading_calendar(self.assets)

        # Collect union of all observed trade dates across the universe.
        all_dates_set = set()
        raw_lookup: Dict[AssetId, Dict[date, Bar]] = {}
        for asset in self.assets:
            asset_bars = sorted(bars_by_asset[asset], key=lambda b: b.trade_date)
            if not asset_bars:
                raise DataError(f"Asset '{asset.canonical}' has zero bars.")
            by_date: Dict[date, Bar] = {}
            for bar in asset_bars:
                by_date[bar.trade_date] = bar
                all_dates_set.add(bar.trade_date)
            raw_lookup[asset] = by_date
            if asset.canonical not in self.data_sources:
                self.data_sources[asset.canonical] = asset_bars[-1].data_source

        self.dates: List[date] = sorted(all_dates_set)
        self._date_to_idx: Dict[date, int] = {d: i for i, d in enumerate(self.dates)}

        # Align every asset onto self.dates, marking missing/suspended days non-tradable.
        self._bars_by_asset: Dict[AssetId, List[Bar]] = {}
        self._dates_by_asset: Dict[AssetId, List[date]] = {}
        self._bars_by_date: Dict[date, Dict[AssetId, Bar]] = {d: {} for d in self.dates}
        self._dfs: Dict[AssetId, pd.DataFrame] = {}

        for asset in self.assets:
            aligned: List[Bar] = []
            last_seen: Optional[Bar] = None
            lookup = raw_lookup[asset]
            for d in self.dates:
                if d in lookup:
                    bar = lookup[d]
                    if bar.prev_close is None and last_seen is not None:
                        bar = bar.model_copy(update={"prev_close": last_seen.close})
                    last_seen = bar
                    aligned.append(bar)
                    self._bars_by_date[d][asset] = bar
                elif last_seen is not None:
                    # Suspended/holiday carry-forward: usable for mark-to-market only.
                    synthetic = Bar(
                        asset=asset,
                        ts=datetime(d.year, d.month, d.day, 21, 0, tzinfo=timezone.utc),
                        trade_date=d,
                        timeframe=self.timeframe,
                        open=last_seen.close,
                        high=last_seen.close,
                        low=last_seen.close,
                        close=last_seen.close,
                        volume=0.0,
                        amount=0.0,
                        prev_close=last_seen.close,
                        is_tradable=False,
                        price_basis=self.price_basis,
                        data_source=last_seen.data_source,
                    )
                    aligned.append(synthetic)
                    self._bars_by_date[d][asset] = synthetic
            self._bars_by_asset[asset] = aligned
            self._dates_by_asset[asset] = [b.trade_date for b in aligned]
            self._dfs[asset] = _bars_to_dataframe(aligned)

        self._filings_by_asset: Dict[AssetId, List[FilingEvent]] = {}
        self._profiles_by_asset: Dict[AssetId, CompanyProfile] = {}
        self._financials_by_asset: Dict[AssetId, List[FinancialRecord]] = {}
        self._corporate_actions_by_asset: Dict[AssetId, List[CorporateAction]] = {}
        self._corporate_actions_by_date: Dict[date, List[CorporateAction]] = {}

        for asset in self.assets:
            events = (filings_by_asset or {}).get(asset, [])
            self._filings_by_asset[asset] = sorted(
                events, key=lambda e: (e.available_at, e.form_type, e.accession_number)
            )
            if profiles_by_asset and asset in profiles_by_asset:
                self._profiles_by_asset[asset] = profiles_by_asset[asset]
            fin_events = (financials_by_asset or {}).get(asset, [])
            self._financials_by_asset[asset] = sorted(
                fin_events,
                key=lambda e: (
                    e.available_at,
                    e.report_type,
                    e.report_date.isoformat() if e.report_date else "",
                ),
            )
            ca_events = sorted(
                (corporate_actions_by_asset or {}).get(asset, []),
                key=lambda c: (c.ex_date, c.action_type.value, c.action_id),
            )
            self._corporate_actions_by_asset[asset] = ca_events
            for ca in ca_events:
                self._corporate_actions_by_date.setdefault(ca.ex_date, []).append(ca)

    @property
    def start_date(self) -> date:
        """Earliest trading date in the panel."""
        return self.dates[0]

    @property
    def end_date(self) -> date:
        """Latest trading date in the panel."""
        return self.dates[-1]

    def resolve_asset(self, asset: Union[str, AssetId]) -> AssetId:
        """Resolve *asset* by canonical key or unique ticker code within this panel."""
        if isinstance(asset, AssetId):
            if asset in self._bars_by_asset:
                return asset
            raise DataError(f"Asset '{asset.canonical}' not found in panel.")

        text = asset.strip()
        if ":" in text:
            parsed = AssetId.parse(text)
            if parsed in self._bars_by_asset:
                return parsed
        upper = text.upper()
        matches = [a for a in self.assets if a.code == upper or a.canonical == text]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            choices = ", ".join(m.canonical for m in matches)
            raise DataError(f"Ambiguous ticker '{asset}'; specify full id: {choices}")
        avail = ", ".join(a.canonical for a in self.assets)
        raise DataError(f"Asset '{asset}' not found in panel. Available: {avail}")

    def bars_on(self, trade_date: date) -> Dict[AssetId, Bar]:
        """Return aligned bars available on *trade_date*."""
        return dict(self._bars_by_date.get(trade_date, {}))

    def bars_for(self, asset: Union[str, AssetId]) -> List[Bar]:
        """Return all aligned bars for *asset*."""
        resolved = self.resolve_asset(asset)
        return list(self._bars_by_asset[resolved])

    def filings_for(self, asset: Union[str, AssetId]) -> List[FilingEvent]:
        """Return all bitemporal filings associated with *asset*."""
        resolved = self.resolve_asset(asset)
        return list(self._filings_by_asset.get(resolved, []))

    def profile_for(self, asset: Union[str, AssetId]) -> Optional[CompanyProfile]:
        """Return company profile metadata for *asset*, if loaded."""
        resolved = self.resolve_asset(asset)
        return self._profiles_by_asset.get(resolved)

    def financials_for(self, asset: Union[str, AssetId]) -> List[FinancialRecord]:
        """Return all bitemporal financial records associated with *asset*."""
        resolved = self.resolve_asset(asset)
        return list(self._financials_by_asset.get(resolved, []))

    def corporate_actions_for(self, asset: Union[str, AssetId]) -> List[CorporateAction]:
        """Return all corporate actions associated with *asset* ordered by ex-date."""
        resolved = self.resolve_asset(asset)
        return list(self._corporate_actions_by_asset.get(resolved, []))

    def corporate_actions_on(self, trade_date: date) -> List[CorporateAction]:
        """Return all corporate actions whose ``ex_date`` equals *trade_date*."""
        return list(self._corporate_actions_by_date.get(trade_date, []))

    def coverage_gaps(self) -> Dict[str, int]:
        """Return per-asset count of non-tradable (suspended/missing) aligned days."""
        return {
            asset.canonical: int(sum(1 for b in self._bars_by_asset[asset] if not b.is_tradable))
            for asset in self.assets
        }

    def industry_map(self) -> Dict[str, str]:
        """Return mapping ``canonical_asset_id -> industry`` for HardRiskGate sector caps."""
        return {
            asset.canonical: prof.industry
            for asset, prof in self._profiles_by_asset.items()
            if prof.industry
        }

    def dataframe_for(self, asset: Union[str, AssetId]) -> pd.DataFrame:
        """Return a copy of the full DataFrame for *asset*."""
        resolved = self.resolve_asset(asset)
        return self._dfs[resolved].copy()

    def pit_view(
        self,
        current_date: date,
        current_ts: Optional[datetime] = None,
        *,
        strict_pit: bool = False,
    ) -> "PITView":
        """Create a strict point-in-time read-only view up to *current_date*."""
        if current_ts is None:
            day_bars = self._bars_by_date.get(current_date, {})
            if day_bars:
                current_ts = max(b.ts for b in day_bars.values())
            else:
                current_ts = datetime(
                    current_date.year,
                    current_date.month,
                    current_date.day,
                    23,
                    59,
                    59,
                    tzinfo=timezone.utc,
                )
        return PITView(self, current_date=current_date, current_ts=current_ts, strict_pit=strict_pit)

    def slice_dates(
        self,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
    ) -> "MarketDataPanel":
        """Return a new :class:`MarketDataPanel` restricted to ``[start_date, end_date]``.

        Used by Walk-Forward OOS splits, ``as_of`` research cutoffs, and the
        Dynamic Prefix-Invariance Look-Ahead Detector.
        """
        s = start_date or self.start_date
        e = end_date or self.end_date
        sliced_bars: Dict[AssetId, List[Bar]] = {}
        sliced_filings: Dict[AssetId, List[FilingEvent]] = {}
        sliced_profiles: Dict[AssetId, CompanyProfile] = {}
        sliced_financials: Dict[AssetId, List[FinancialRecord]] = {}
        sliced_cas: Dict[AssetId, List[CorporateAction]] = {}
        end_ts = datetime(e.year, e.month, e.day, 23, 59, 59, tzinfo=timezone.utc)

        for asset in self.assets:
            bars = [b for b in self._bars_by_asset[asset] if s <= b.trade_date <= e]
            if bars:
                sliced_bars[asset] = bars
                # Crucially truncate future filings, financials, and corporate actions.
                sliced_filings[asset] = [
                    f for f in self._filings_by_asset.get(asset, []) if f.available_at <= end_ts
                ]
                sliced_financials[asset] = [
                    r for r in self._financials_by_asset.get(asset, []) if r.available_at <= end_ts
                ]
                sliced_cas[asset] = [
                    c for c in self._corporate_actions_by_asset.get(asset, []) if s <= c.ex_date <= e
                ]
                if asset in self._profiles_by_asset:
                    sliced_profiles[asset] = self._profiles_by_asset[asset]

        if not sliced_bars:
            raise DataError(f"No bars remain in panel slice [{s}, {e}].")

        return MarketDataPanel(
            sliced_bars,
            filings_by_asset=sliced_filings,
            profiles_by_asset=sliced_profiles,
            financials_by_asset=sliced_financials,
            corporate_actions_by_asset=sliced_cas,
            timeframe=self.timeframe,
            price_basis=self.price_basis,
            data_sources=self.data_sources,
            currencies=self.currencies,
            trading_calendar=self.trading_calendar,
            snapshot_id=self.snapshot_id,
        )

    def market_summary(
        self,
        *,
        as_of: Optional[date] = None,
        strict_pit: bool = False,
    ) -> Dict[str, Any]:
        """Compute deterministic regime diagnostics bounded strictly by *as_of*.

        When *as_of* is supplied, all bars, filings, and financials after
        *as_of* are excluded so historical agent research cannot peek into the
        future. In ``strict_pit=True`` mode, undated or estimated historical
        fundamentals (``disclosure_is_estimated=True``) are treated as
        unavailable; in beginner mode (``strict_pit=False``) they remain
        visible with an explicit warning.
        """
        effective_panel = self.slice_dates(end_date=as_of) if as_of is not None else self
        effective_as_of = as_of or effective_panel.end_date
        cutoff_ts = datetime(
            effective_as_of.year,
            effective_as_of.month,
            effective_as_of.day,
            23,
            59,
            59,
            tzinfo=timezone.utc,
        )

        per_asset: Dict[str, Any] = {}
        excluded_estimated_count = 0
        included_estimated_count = 0

        for asset in effective_panel.assets:
            df = effective_panel._dfs[asset]
            tradable = df[df["is_tradable"]]
            if tradable.empty:
                continue
            closes = tradable["close"].astype(float)
            returns = closes.pct_change().dropna()
            total_ret = ((closes.iloc[-1] / closes.iloc[0]) - 1.0) * 100.0 if closes.iloc[0] > 0 else 0.0
            ann_vol = float(returns.std() * math.sqrt(252) * 100.0) if len(returns) > 1 else 0.0
            rolling_peak = closes.cummax()
            max_dd = float(((rolling_peak - closes) / rolling_peak).max() * 100.0) if not closes.empty else 0.0
            avg_dollar_vol = float((tradable["close"] * tradable["volume"]).mean())
            trend = "uptrend" if total_ret > 5.0 else ("downtrend" if total_ret < -5.0 else "sideways")

            filings = [
                f for f in effective_panel._filings_by_asset.get(asset, []) if f.available_at <= cutoff_ts
            ]
            prof = effective_panel._profiles_by_asset.get(asset)
            raw_fins = [
                r for r in effective_panel._financials_by_asset.get(asset, []) if r.available_at <= cutoff_ts
            ]
            fins: List[FinancialRecord] = []
            for rec in raw_fins:
                if rec.disclosure_is_estimated:
                    if strict_pit:
                        excluded_estimated_count += 1
                        continue
                    included_estimated_count += 1
                fins.append(rec)

            per_asset[asset.canonical] = {
                "bars": int(len(tradable)),
                "suspended_days": int((~df["is_tradable"]).sum()),
                "start_close": round(float(closes.iloc[0]), 4),
                "end_close": round(float(closes.iloc[-1]), 4),
                "total_return_pct": round(float(total_ret), 2),
                "annualized_volatility_pct": round(ann_vol, 2),
                "max_drawdown_pct": round(max_dd, 2),
                "avg_daily_dollar_volume": round(avg_dollar_vol, 2),
                "regime": trend,
                "currency": effective_panel.currencies.get(asset.canonical, "USD"),
                "data_source": effective_panel.data_sources.get(asset.canonical, "unknown"),
                "company_name": prof.name if prof else "",
                "industry": prof.industry if prof else "Unknown",
                "recent_filings": [
                    {
                        "form_type": f.form_type,
                        "filing_date": f.available_at.date().isoformat(),
                        "report_date": f.report_date.isoformat() if f.report_date else None,
                        "title": f.title,
                    }
                    for f in filings[-5:]
                ],
                "recent_financials": [
                    {
                        "report_type": r.report_type,
                        "available_date": r.available_at.date().isoformat(),
                        "report_date": r.report_date.isoformat() if r.report_date else None,
                        "disclosure_is_estimated": r.disclosure_is_estimated,
                        "revenue": r.revenue,
                        "net_income": r.net_income,
                        "eps": r.eps,
                    }
                    for r in fins[-4:]
                ],
            }

        warnings: List[str] = []
        if included_estimated_count > 0:
            warnings.append(
                f"{included_estimated_count} financial record(s) used an estimated +45d disclosure lag "
                "because vendor filing_date was absent. Enable strict_pit=True to exclude estimated "
                "fundamentals in historical research."
            )

        # Compute deterministic SHA-256 over the cutoff-bounded evidence payload (excluding volatile snapshot_id).
        canonical_evidence = {
            "as_of": effective_as_of.isoformat(),
            "strict_pit": strict_pit,
            "start_date": effective_panel.start_date.isoformat(),
            "end_date": effective_panel.end_date.isoformat(),
            "trading_days": len(effective_panel.dates),
            "trading_calendar": effective_panel.trading_calendar,
            "price_basis": effective_panel.price_basis.value,
            "excluded_estimated_financials": excluded_estimated_count,
            "warnings": warnings,
            "assets": per_asset,
        }
        evidence_sha256 = hashlib.sha256(
            json.dumps(canonical_evidence, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()

        return {
            "snapshot_id": self.snapshot_id,
            **canonical_evidence,
            "evidence_sha256": evidence_sha256,
        }


class PITView:
    """Point-in-Time read-only slice of :class:`MarketDataPanel` at ``current_date``.

    Prevents look-ahead bias structurally: callers cannot inspect any bar after
    ``current_date`` or any filing with ``available_at > current_ts``.
    """

    def __init__(
        self,
        panel: MarketDataPanel,
        *,
        current_date: date,
        current_ts: datetime,
        strict_pit: bool = False,
    ) -> None:
        self._panel = panel
        self.current_date = current_date
        self.current_ts = current_ts
        self.strict_pit = strict_pit

    @property
    def universe(self) -> List[AssetId]:
        """Assets available in the underlying universe."""
        return list(self._panel.assets)

    def _default_asset(self, asset: Optional[Union[str, AssetId]]) -> AssetId:
        if asset is None:
            if len(self._panel.assets) != 1:
                raise DataError(
                    "Multiple assets in universe; pass an explicit asset symbol "
                    f"(e.g., '{self._panel.assets[0].canonical}')."
                )
            return self._panel.assets[0]
        return self._panel.resolve_asset(asset)

    def history(
        self,
        asset: Optional[Union[str, AssetId]] = None,
        lookback: Optional[int] = None,
    ) -> pd.DataFrame:
        """Return PIT-safe historical OHLCV rows with ``date <= current_date``.

        Args:
            asset: Target asset (optional when universe has a single asset).
            lookback: Optional maximum number of most recent bars to return.
        """
        resolved = self._default_asset(asset)
        dates = self._panel._dates_by_asset[resolved]
        end_idx = bisect_right(dates, self.current_date)
        start_idx = max(0, end_idx - lookback) if (lookback is not None and lookback > 0) else 0
        sliced = self._panel._dfs[resolved].iloc[start_idx:end_idx]
        return sliced.reset_index(drop=True).copy()

    def close_series(
        self,
        asset: Optional[Union[str, AssetId]] = None,
        lookback: Optional[int] = None,
    ) -> pd.Series:
        """Return PIT-safe close price series as float64."""
        resolved = self._default_asset(asset)
        dates = self._panel._dates_by_asset[resolved]
        end_idx = bisect_right(dates, self.current_date)
        start_idx = max(0, end_idx - lookback) if (lookback is not None and lookback > 0) else 0
        return self._panel._dfs[resolved]["close"].iloc[start_idx:end_idx].astype(np.float64)

    def latest_bar(self, asset: Optional[Union[str, AssetId]] = None) -> Optional[Bar]:
        """Return the bar for *asset* on ``current_date``, or ``None`` if absent."""
        resolved = self._default_asset(asset)
        return self._panel._bars_by_date.get(self.current_date, {}).get(resolved)

    def filings(
        self,
        asset: Optional[Union[str, AssetId]] = None,
        form_types: Optional[Sequence[str]] = None,
    ) -> List[FilingEvent]:
        """Return PIT-safe regulatory filings with ``available_at <= current_ts``.

        Uses ``available_at`` (SEC ``filing_date``) rather than ``report_date``
        so strategies never act on unannounced financial results.
        """
        resolved = self._default_asset(asset)
        allowed = {ft.upper() for ft in form_types} if form_types else None
        results: List[FilingEvent] = []
        for event in self._panel._filings_by_asset.get(resolved, []):
            if event.available_at <= self.current_ts:
                if allowed is None or event.form_type.upper() in allowed:
                    results.append(event)
        return results

    def profile_info(
        self, asset: Optional[Union[str, AssetId]] = None
    ) -> Optional[CompanyProfile]:
        """Return company profile metadata (name, industry, sector) for *asset*."""
        resolved = self._default_asset(asset)
        return self._panel._profiles_by_asset.get(resolved)

    def financials(
        self,
        asset: Optional[Union[str, AssetId]] = None,
        report_type: Optional[str] = None,
    ) -> List[FinancialRecord]:
        """Return PIT-safe financial records strictly gated by ``available_at <= current_ts``.

        In ``strict_pit=True`` mode, records whose disclosure date was estimated
        (``disclosure_is_estimated=True``) are treated as unavailable.
        """
        resolved = self._default_asset(asset)
        target_type = report_type.upper() if report_type else None
        results: List[FinancialRecord] = []
        for rec in self._panel._financials_by_asset.get(resolved, []):
            if rec.available_at <= self.current_ts:
                if self.strict_pit and rec.disclosure_is_estimated:
                    continue
                if target_type is None or rec.report_type.upper() == target_type:
                    results.append(rec)
        return results
