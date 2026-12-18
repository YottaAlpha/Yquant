# yquant/data/yquoter_feed.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Yquoter v0.5.0 DataFeed adapter for multi-market OHLCV and SEC filings."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Union

import pandas as pd
import yquoter

from yquant.core.exceptions import DataError
from yquant.core.logger import get_logger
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

logger = get_logger(__name__)

_TIMEFRAME_TO_KLT: Dict[Timeframe, int] = {
    Timeframe.D1: 101,
    Timeframe.W1: 102,
}

_FQT_TO_BASIS: Dict[int, PriceBasis] = {
    0: PriceBasis.RAW,
    1: PriceBasis.FORWARD_ADJUSTED,
    2: PriceBasis.SPLIT_ADJUSTED,
}


def _parse_date(raw: object) -> date:
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    text = str(raw).strip()[:10]
    if len(text) == 8 and text.isdigit():
        return date(int(text[:4]), int(text[4:6]), int(text[6:8]))
    return pd.to_datetime(text).date()


def _market_close_utc(trade_date: date, market: str) -> datetime:
    """Approximate exchange regular-session close timestamp in UTC."""
    m = market.lower()
    if m == "cn":
        return datetime(trade_date.year, trade_date.month, trade_date.day, 7, 0, tzinfo=timezone.utc)
    if m == "hk":
        return datetime(trade_date.year, trade_date.month, trade_date.day, 8, 0, tzinfo=timezone.utc)
    # US regular close 16:00 ET (~21:00 UTC winter / 20:00 UTC summer).
    return datetime(trade_date.year, trade_date.month, trade_date.day, 21, 0, tzinfo=timezone.utc)


def _df_to_bars(
    df: pd.DataFrame,
    asset: AssetId,
    *,
    timeframe: Timeframe,
    price_basis: PriceBasis,
) -> List[Bar]:
    if df is None or df.empty:
        return []
    source = str(df.attrs.get("source", "yquoter"))
    work = df.copy()
    work["_parsed_date"] = work["date"].apply(_parse_date)
    work = work.sort_values("_parsed_date").drop_duplicates(subset=["_parsed_date"], keep="last")

    bars: List[Bar] = []
    prev_close: Optional[float] = None
    for _, row in work.iterrows():
        td: date = row["_parsed_date"]
        open_p = float(row["open"])
        high_p = float(row["high"])
        low_p = float(row["low"])
        close_p = float(row["close"])
        vol = float(row.get("vol", row.get("volume", 0.0)) or 0.0)
        amt = float(row.get("amount", close_p * vol) or 0.0)
        bars.append(
            Bar(
                asset=asset,
                ts=_market_close_utc(td, asset.market),
                trade_date=td,
                timeframe=timeframe,
                open=open_p,
                high=high_p,
                low=low_p,
                close=close_p,
                volume=vol,
                amount=amt,
                prev_close=prev_close,
                is_tradable=True,
                price_basis=price_basis,
                data_source=source,
            )
        )
        prev_close = close_p
    return bars


def _df_to_filings(df: pd.DataFrame, asset: AssetId) -> List[FilingEvent]:
    if df is None or df.empty:
        return []
    source = str(df.attrs.get("source", "sec_edgar"))
    events: List[FilingEvent] = []
    for _, row in df.iterrows():
        raw_filing = row.get("filing_date")
        if not raw_filing or pd.isna(raw_filing):
            continue
        f_date = _parse_date(raw_filing)
        raw_report = row.get("report_date")
        r_date: Optional[date] = None
        if raw_report and not pd.isna(raw_report) and str(raw_report).strip():
            try:
                r_date = _parse_date(raw_report)
            except Exception:
                r_date = None
        # Mark available at end of filing date UTC to avoid intraday look-ahead.
        available_at = datetime(f_date.year, f_date.month, f_date.day, 23, 59, 59, tzinfo=timezone.utc)
        events.append(
            FilingEvent(
                asset=asset,
                form_type=str(row.get("form_type", "")),
                report_date=r_date,
                available_at=available_at,
                accession_number=str(row.get("accession_number", "")),
                title=str(row.get("title", "")),
                url=str(row.get("url", "")),
                data_source=source,
            )
        )
    return events


def _first_non_empty(row: Any, keys: Sequence[str]) -> str:
    for k in keys:
        if k in row and row[k] is not None and not pd.isna(row[k]):
            text = str(row[k]).strip()
            if text:
                return text
    return ""


def _first_float(row: Any, keys: Sequence[str]) -> Optional[float]:
    for k in keys:
        if k in row and row[k] is not None and not pd.isna(row[k]):
            try:
                return float(row[k])
            except (TypeError, ValueError):
                continue
    return None


def _df_to_profile(df: pd.DataFrame, asset: AssetId) -> Optional[CompanyProfile]:
    if df is None or df.empty:
        return None
    row = df.iloc[0]
    source = str(df.attrs.get("source", "yquoter"))
    return CompanyProfile(
        asset=asset,
        name=_first_non_empty(row, ("NAME", "name", "SECURITY_NAME_ABBR", "shortName")),
        industry=_first_non_empty(row, ("INDUSTRY", "industry", "SECTOR", "sector")) or "Unknown",
        sector=_first_non_empty(row, ("SECTOR", "sector", "INDUSTRY", "industry")),
        exchange=_first_non_empty(row, ("EXCHANGE", "exchange")),
        listing_date=_first_non_empty(row, ("LISTING_DATE", "listing_date")) or None,
        main_business=_first_non_empty(row, ("MAIN_BUSINESS", "main_business", "BUSINESS_SCOPE")),
        cik=_first_non_empty(row, ("CIK", "cik")),
        data_source=source,
    )


def _df_to_financials(
    df: pd.DataFrame,
    asset: AssetId,
    *,
    report_type: str = "LRB",
) -> List[FinancialRecord]:
    if df is None or df.empty:
        return []
    source = str(df.attrs.get("source", "yquoter"))
    records: List[FinancialRecord] = []
    for _, row in df.iterrows():
        raw_filing = _first_non_empty(
            row, ("filing_date", "FILING_DATE", "NOTICE_DATE", "notice_date", "filed")
        )
        raw_report = _first_non_empty(
            row, ("REPORT_DATE", "report_date", "end_date", "fiscalDateEnding", "date")
        )
        r_date: Optional[date] = None
        if raw_report:
            try:
                r_date = _parse_date(raw_report)
            except Exception:
                r_date = None

        estimated = False
        if raw_filing:
            try:
                avail_date = _parse_date(raw_filing)
            except Exception:
                avail_date = None
        else:
            avail_date = None

        if avail_date is None:
            if r_date is None:
                continue
            # Apply conservative 45-day statutory disclosure lag when filing_date is absent.
            avail_date = r_date + timedelta(days=45)
            estimated = True

        available_at = datetime(
            avail_date.year, avail_date.month, avail_date.day, 23, 59, 59, tzinfo=timezone.utc
        )
        metrics: Dict[str, Any] = {}
        for col in df.columns:
            val = row[col]
            if val is not None and not pd.isna(val):
                metrics[str(col)] = float(val) if isinstance(val, (int, float)) else str(val)

        records.append(
            FinancialRecord(
                asset=asset,
                report_type=report_type,
                report_date=r_date,
                available_at=available_at,
                disclosure_is_estimated=estimated,
                revenue=_first_float(
                    row,
                    (
                        "TOTAL_OPERATE_INCOME",
                        "OPERATE_INCOME",
                        "Revenues",
                        "RevenueFromContractWithCustomerExcludingAssessedTax",
                        "Total Revenue",
                        "revenue",
                    ),
                ),
                net_income=_first_float(
                    row,
                    ("NETPROFIT", "PARENT_NETPROFIT", "NetIncomeLoss", "Net Income", "net_income"),
                ),
                eps=_first_float(
                    row,
                    ("BASIC_EPS", "EarningsPerShareBasic", "EarningsPerShareDiluted", "eps"),
                ),
                operating_cash_flow=_first_float(
                    row,
                    ("NETCASH_OPERATE", "NetCashProvidedByUsedInOperatingActivities", "operating_cash_flow"),
                ),
                total_assets=_first_float(row, ("TOTAL_ASSETS", "Assets", "total_assets")),
                total_liabilities=_first_float(
                    row, ("TOTAL_LIABILITIES", "Liabilities", "total_liabilities")
                ),
                metrics=metrics,
                data_source=source,
            )
        )
    return records


class YquoterDataFeed(DataFeed):
    """Production :class:`DataFeed` backed by ``yquoter>=0.5.0`` multi-source routing."""

    def __init__(self, source: Optional[str] = None) -> None:
        """Initialize the feed with an optional Yquoter data source override (default ``auto``)."""
        self.source = source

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
        """Fetch and align OHLCV bars (plus optional filings, profiles & PIT financials) via Yquoter."""
        if timeframe not in _TIMEFRAME_TO_KLT:
            raise DataError(
                f"YquoterDataFeed does not support timeframe '{timeframe.value}' in V0.1. "
                f"Supported: {[t.value for t in _TIMEFRAME_TO_KLT]}"
            )
        klt = _TIMEFRAME_TO_KLT[timeframe]
        price_basis = _FQT_TO_BASIS.get(fqt, PriceBasis.FORWARD_ADJUSTED)
        resolved_end = end_date or date.today().isoformat()

        bars_by_asset: Dict[AssetId, List[Bar]] = {}
        filings_by_asset: Dict[AssetId, List[FilingEvent]] = {}
        profiles_by_asset: Dict[AssetId, CompanyProfile] = {}
        financials_by_asset: Dict[AssetId, List[FinancialRecord]] = {}
        sources_map: Dict[str, str] = {}

        for raw in assets:
            asset = AssetId.parse(raw, default_market=default_market)
            stock = yquoter.Stock(asset.market, asset.code, loader=self.source)
            try:
                df = stock.get_history(
                    start_date=start_date,
                    end_date=resolved_end,
                    klt=klt,
                    fqt=fqt,
                    fields="basic",
                )
            except Exception as exc:
                raise DataError(
                    f"Yquoter failed to fetch history for {asset.canonical}: {exc}"
                ) from exc

            bars = _df_to_bars(df, asset, timeframe=timeframe, price_basis=price_basis)
            if not bars:
                raise DataError(
                    f"No historical OHLCV bars returned by Yquoter for {asset.canonical} "
                    f"({start_date} to {resolved_end})."
                )
            bars_by_asset[asset] = bars
            sources_map[asset.canonical] = bars[-1].data_source

            if include_filings and asset.market == "us":
                try:
                    fdf = stock.get_filings(form_types=["10-K", "10-Q", "8-K"], limit=40)
                    filings_by_asset[asset] = _df_to_filings(fdf, asset)
                except Exception as exc:
                    logger.warning("Failed to fetch SEC filings for %s: %s", asset.canonical, exc)
                    filings_by_asset[asset] = []

            if include_profile:
                try:
                    pdf = stock.get_profile()
                    prof_obj = _df_to_profile(pdf, asset)
                    if prof_obj is not None:
                        profiles_by_asset[asset] = prof_obj
                except Exception as exc:
                    logger.warning("Failed to fetch profile for %s: %s", asset.canonical, exc)

            if include_financials:
                try:
                    fin_df = stock.get_financials(report_type="LRB", limit=12)
                    financials_by_asset[asset] = _df_to_financials(fin_df, asset, report_type="LRB")
                except Exception as exc:
                    logger.warning("Failed to fetch financials for %s: %s", asset.canonical, exc)
                    financials_by_asset[asset] = []

        currencies_map: Dict[str, str] = {}
        market_currency = {"us": "USD", "cn": "CNY", "hk": "HKD"}
        for a in bars_by_asset:
            currencies_map[a.canonical] = market_currency.get(a.market, "USD")

        return MarketDataPanel(
            bars_by_asset,
            filings_by_asset=filings_by_asset,
            profiles_by_asset=profiles_by_asset,
            financials_by_asset=financials_by_asset,
            timeframe=timeframe,
            price_basis=price_basis,
            data_sources=sources_map,
            currencies=currencies_map,
        )

    def search_symbols(
        self,
        query: str,
        *,
        market: Optional[str] = None,
        limit: int = 10,
    ) -> List[Dict[str, Any]]:
        """Search tradable symbols via ``yquoter.search_symbols``."""
        df = yquoter.search_symbols(query=query, market=market, limit=limit, source=self.source)
        if df is None or df.empty:
            return []
        return df.to_dict(orient="records")

    def get_company_profile(self, asset: Union[str, AssetId]) -> Optional[CompanyProfile]:
        """Fetch structured :class:`CompanyProfile` metadata via Yquoter."""
        resolved = AssetId.parse(asset)
        stock = yquoter.Stock(resolved.market, resolved.code, loader=self.source)
        return _df_to_profile(stock.get_profile(), resolved)

    def get_recent_news(self, asset: Union[str, AssetId], limit: int = 10) -> List[Dict[str, Any]]:
        """Fetch recent company news headlines via Yquoter."""
        resolved = AssetId.parse(asset)
        stock = yquoter.Stock(resolved.market, resolved.code, loader=self.source)
        df = stock.get_news(limit=limit)
        if df is None or df.empty:
            return []
        return df.to_dict(orient="records")

    def get_latest_bars(
        self,
        assets: Sequence[Union[str, AssetId]],
        *,
        default_market: str = "us",
    ) -> Dict[AssetId, Bar]:
        """Fetch latest quote or most recent daily close bar per asset via Yquoter."""
        result: Dict[AssetId, Bar] = {}
        today = date.today()
        lookback_start = (today - timedelta(days=14)).isoformat()

        for raw in assets:
            asset = AssetId.parse(raw, default_market=default_market)
            stock = yquoter.Stock(asset.market, asset.code, loader=self.source)
            bar: Optional[Bar] = None

            try:
                rt = stock.get_realtime()
                if rt is not None and not rt.empty:
                    row = rt.iloc[0]
                    latest = float(row.get("latest", row.get("close", 0.0)) or 0.0)
                    if latest > 0:
                        open_p = float(row.get("open", latest) or latest)
                        high_p = float(row.get("high", latest) or latest)
                        low_p = float(row.get("low", latest) or latest)
                        prev_c = row.get("pre_close")
                        vol = float(row.get("vol", 0.0) or 0.0)
                        bar = Bar(
                            asset=asset,
                            ts=datetime.now(timezone.utc),
                            trade_date=today,
                            timeframe=Timeframe.D1,
                            open=open_p,
                            high=max(high_p, latest),
                            low=min(low_p, latest) if low_p > 0 else latest,
                            close=latest,
                            volume=vol,
                            amount=float(row.get("amount", latest * vol) or 0.0),
                            prev_close=float(prev_c) if prev_c is not None and not pd.isna(prev_c) else None,
                            is_tradable=True,
                            price_basis=PriceBasis.RAW,
                            data_source=str(rt.attrs.get("source", "yquoter")),
                        )
            except Exception as exc:
                logger.debug("Realtime quote fallback to history for %s: %s", asset.canonical, exc)

            if bar is None:
                df = stock.get_history(start_date=lookback_start, end_date=today.isoformat())
                bars = _df_to_bars(
                    df,
                    asset,
                    timeframe=Timeframe.D1,
                    price_basis=PriceBasis.FORWARD_ADJUSTED,
                )
                if not bars:
                    raise DataError(f"Could not fetch latest quote or bar for {asset.canonical}.")
                bar = bars[-1]

            result[asset] = bar
        return result
