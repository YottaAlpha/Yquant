# yquant/strategy/base.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Progressive 3-tier Strategy ABC and beginner-ergonomic PIT :class:`StrategyContext`."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple, Type, Union

import pandas as pd
from pydantic import BaseModel

from yquant.core.exceptions import StrategyError
from yquant.core.models import (
    AssetId,
    Bar,
    CompanyProfile,
    FilingEvent,
    Fill,
    FinancialRecord,
    OrderIntent,
    PortfolioState,
)
from yquant.data.panel import PITView
from yquant.profiles.base import MarketAccountProfile
from yquant.strategy.indicators import (
    IndicatorValue,
    atr,
    bollinger,
    cross_above,
    cross_below,
    ema,
    roc,
    rolling_volatility,
    rsi,
    sma,
)

_RESERVED_STRATEGY_ATTRS = frozenset(
    {"name", "description", "params_model", "version", "author"}
)
_PRIMITIVE_PARAM_TYPES = (int, float, bool, str)


class StrategyContext:
    """Read-only PIT market & portfolio facade with beginner-friendly indicators and actions.

    Strategies can emit orders either imperatively (``ctx.target_weight(0.8)``,
    ``ctx.buy(...)``, ``ctx.sell_all()``) or functionally by returning a
    ``list[OrderIntent]`` from ``on_bar(ctx)``. Both merge cleanly into the
    exact same deterministic execution and HardRiskGate pipeline.
    """

    def __init__(
        self,
        *,
        pit: PITView,
        portfolio: PortfolioState,
        profile: MarketAccountProfile,
    ) -> None:
        self._pit = pit
        # Deep-copy PortfolioState so user strategy code can never mutate ledger state.
        self._portfolio = portfolio.model_copy(deep=True)
        self._profile = profile
        self._buffered_intents: List[OrderIntent] = []
        self._recorded: Dict[str, Any] = {}

    # ------------------------------------------------------------------
    # Time, Universe & Profile Properties
    # ------------------------------------------------------------------

    @property
    def now(self) -> datetime:
        """Current point-in-time UTC timestamp."""
        return self._pit.current_ts

    @property
    def trade_date(self) -> date:
        """Current exchange-local trading date."""
        return self._pit.current_date

    @property
    def universe(self) -> List[AssetId]:
        """Ordered list of assets in the active universe."""
        return self._pit.universe

    @property
    def profile(self) -> MarketAccountProfile:
        """Active market/account rules profile."""
        return self._profile

    @property
    def portfolio(self) -> PortfolioState:
        """Immutable copy of current portfolio state."""
        return self._portfolio

    # ------------------------------------------------------------------
    # Portfolio Shortcuts
    # ------------------------------------------------------------------

    @property
    def equity(self) -> float:
        """Total account equity (cash + market value)."""
        return self._portfolio.equity

    @property
    def cash(self) -> float:
        """Total account cash (settled + unsettled)."""
        return self._portfolio.total_cash

    @property
    def settled_cash(self) -> float:
        """Settled cash immediately eligible for buys without GFV risk."""
        return self._portfolio.settled_cash

    def _resolve(self, asset: Optional[Union[str, AssetId]]) -> AssetId:
        return self._pit._default_asset(asset)

    def position_qty(self, asset: Optional[Union[str, AssetId]] = None) -> float:
        """Return currently held share quantity for *asset*."""
        resolved = self._resolve(asset)
        pos = self._portfolio.positions.get(resolved.canonical)
        return pos.qty if pos is not None else 0.0

    def sellable_qty(self, asset: Optional[Union[str, AssetId]] = None) -> float:
        """Return shares immediately eligible to sell under T+1 rules."""
        resolved = self._resolve(asset)
        pos = self._portfolio.positions.get(resolved.canonical)
        return pos.sellable_qty if pos is not None else 0.0

    def has_position(self, asset: Optional[Union[str, AssetId]] = None) -> bool:
        """Return True if *asset* has a non-zero open position."""
        return self.position_qty(asset) > 1e-8

    def position_weight(self, asset: Optional[Union[str, AssetId]] = None) -> float:
        """Return current portfolio weight [0..1] of *asset*."""
        eq = self.equity
        if eq <= 0.0:
            return 0.0
        resolved = self._resolve(asset)
        pos = self._portfolio.positions.get(resolved.canonical)
        return (pos.market_value / eq) if pos is not None else 0.0

    # ------------------------------------------------------------------
    # PIT Data & Built-in Indicator Helpers
    # ------------------------------------------------------------------

    def history(
        self,
        asset: Optional[Union[str, AssetId]] = None,
        lookback: Optional[int] = None,
    ) -> pd.DataFrame:
        """Return PIT-safe OHLCV history with ``date <= trade_date``."""
        return self._pit.history(asset, lookback=lookback)

    def latest_bar(self, asset: Optional[Union[str, AssetId]] = None) -> Optional[Bar]:
        """Return today's bar for *asset*, or ``None`` if absent."""
        return self._pit.latest_bar(asset)

    def filings(
        self,
        asset: Optional[Union[str, AssetId]] = None,
        form_types: Optional[Sequence[str]] = None,
    ) -> List[FilingEvent]:
        """Return PIT-safe regulatory filings with ``available_at <= now``."""
        return self._pit.filings(asset, form_types=form_types)

    def profile_info(self, asset: Optional[Union[str, AssetId]] = None) -> Optional[CompanyProfile]:
        """Return Yquoter company metadata (name, industry, sector) for *asset*."""
        return self._pit.profile_info(asset)

    def industry(self, asset: Optional[Union[str, AssetId]] = None) -> str:
        """Return normalized industry label for *asset* (``'Unknown'`` if unavailable)."""
        prof = self.profile_info(asset)
        return prof.industry if prof is not None and prof.industry else "Unknown"

    def financials(
        self,
        asset: Optional[Union[str, AssetId]] = None,
        report_type: Optional[str] = None,
    ) -> List[FinancialRecord]:
        """Return PIT-safe financial statement records gated strictly by ``available_at <= now``."""
        return self._pit.financials(asset, report_type=report_type)

    def latest_financial(
        self,
        asset: Optional[Union[str, AssetId]] = None,
        report_type: Optional[str] = None,
    ) -> Optional[FinancialRecord]:
        """Return the most recently disclosed PIT financial record, or ``None`` if none yet."""
        recs = self.financials(asset, report_type=report_type)
        return recs[-1] if recs else None

    def price(self, asset: Optional[Union[str, AssetId]] = None) -> float:
        """Return current bar close price for *asset* (NaN if unavailable)."""
        bar = self.latest_bar(asset)
        return bar.close if bar is not None else float("nan")

    @property
    def close(self) -> float:
        """Single-asset convenience shortcut for today's close price."""
        return self.price()

    @property
    def open(self) -> float:
        """Single-asset convenience shortcut for today's open price."""
        bar = self.latest_bar()
        return bar.open if bar is not None else float("nan")

    @property
    def high(self) -> float:
        """Single-asset convenience shortcut for today's high price."""
        bar = self.latest_bar()
        return bar.high if bar is not None else float("nan")

    @property
    def low(self) -> float:
        """Single-asset convenience shortcut for today's low price."""
        bar = self.latest_bar()
        return bar.low if bar is not None else float("nan")

    @property
    def volume(self) -> float:
        """Single-asset convenience shortcut for today's volume."""
        bar = self.latest_bar()
        return bar.volume if bar is not None else 0.0

    def ma(self, window: int, asset: Optional[Union[str, AssetId]] = None) -> IndicatorValue:
        """N-period Simple Moving Average on PIT closes."""
        return sma(self._pit.close_series(asset), window=window)

    def ema(self, window: int, asset: Optional[Union[str, AssetId]] = None) -> IndicatorValue:
        """N-period Exponential Moving Average on PIT closes."""
        return ema(self._pit.close_series(asset), window=window)

    def rsi(self, window: int = 14, asset: Optional[Union[str, AssetId]] = None) -> IndicatorValue:
        """N-period Relative Strength Index (0..100) on PIT closes."""
        return rsi(self._pit.close_series(asset), window=window)

    def boll(
        self,
        window: int = 20,
        num_std: float = 2.0,
        asset: Optional[Union[str, AssetId]] = None,
    ) -> Tuple[IndicatorValue, IndicatorValue, IndicatorValue]:
        """Bollinger Bands returning ``(upper, mid, lower)`` on PIT closes."""
        return bollinger(self._pit.close_series(asset), window=window, num_std=num_std)

    def atr(self, window: int = 14, asset: Optional[Union[str, AssetId]] = None) -> IndicatorValue:
        """N-period Average True Range on PIT OHLCV bars."""
        return atr(self._pit.history(asset), window=window)

    def roc(self, window: int = 10, asset: Optional[Union[str, AssetId]] = None) -> IndicatorValue:
        """N-period percentage Rate of Change (momentum %) on PIT closes."""
        return roc(self._pit.close_series(asset), window=window)

    def volatility(
        self,
        window: int = 20,
        asset: Optional[Union[str, AssetId]] = None,
    ) -> IndicatorValue:
        """Annualized percentage rolling volatility over *window* daily returns."""
        return rolling_volatility(self._pit.close_series(asset), window=window)

    @staticmethod
    def cross_above(
        fast: Union[IndicatorValue, pd.Series, float, int],
        slow: Union[IndicatorValue, pd.Series, float, int],
    ) -> bool:
        """Return True when *fast* crossed above *slow* on today's bar."""
        return cross_above(fast, slow)

    @staticmethod
    def cross_below(
        fast: Union[IndicatorValue, pd.Series, float, int],
        slow: Union[IndicatorValue, pd.Series, float, int],
    ) -> bool:
        """Return True when *fast* crossed below *slow* on today's bar."""
        return cross_below(fast, slow)

    # ------------------------------------------------------------------
    # Beginner-Friendly Imperative Order & Debug Recording Helpers
    # ------------------------------------------------------------------

    def target_weight(
        self,
        weight: float,
        asset: Optional[Union[str, AssetId]] = None,
        *,
        reason: str = "",
    ) -> None:
        """Queue an intent to rebalance *asset* to *weight* (0.0..1.0) of equity."""
        resolved = self._resolve(asset)
        self._buffered_intents.append(
            OrderIntent.target_weight(resolved, weight=weight, reason=reason)
        )

    def target_notional(
        self,
        notional: float,
        asset: Optional[Union[str, AssetId]] = None,
        *,
        reason: str = "",
    ) -> None:
        """Queue an intent to hold *notional* currency exposure in *asset*."""
        resolved = self._resolve(asset)
        self._buffered_intents.append(
            OrderIntent.target_notional(resolved, notional=notional, reason=reason)
        )

    def buy(
        self,
        qty: Optional[float] = None,
        *,
        notional: Optional[float] = None,
        asset: Optional[Union[str, AssetId]] = None,
        reason: str = "",
    ) -> None:
        """Queue a buy intent by share *qty* or currency *notional*."""
        resolved = self._resolve(asset)
        if qty is None and notional is not None:
            px = self.price(resolved)
            if px > 0:
                qty = notional / px
        if qty is not None and qty > 0:
            self._buffered_intents.append(OrderIntent.buy(resolved, qty=qty, reason=reason))

    def sell(
        self,
        qty: float,
        asset: Optional[Union[str, AssetId]] = None,
        *,
        reason: str = "",
    ) -> None:
        """Queue an explicit share quantity sell intent."""
        resolved = self._resolve(asset)
        if qty > 0:
            self._buffered_intents.append(OrderIntent.sell(resolved, qty=qty, reason=reason))

    def sell_all(
        self,
        asset: Optional[Union[str, AssetId]] = None,
        *,
        reason: str = "",
    ) -> None:
        """Queue a full position liquidation intent for *asset*."""
        resolved = self._resolve(asset)
        self._buffered_intents.append(OrderIntent.sell_all(resolved, reason=reason))

    def record(self, **metrics: Any) -> None:
        """Record custom indicator values on the current bar for decision debugging."""
        for key, val in metrics.items():
            if isinstance(val, IndicatorValue):
                self._recorded[key] = val.to_json_scalar()
            elif isinstance(val, float) and pd.isna(val):
                self._recorded[key] = None
            else:
                self._recorded[key] = val

    def _drain_intents(self) -> List[OrderIntent]:
        intents = list(self._buffered_intents)
        self._buffered_intents.clear()
        return intents

    def _drain_recorded(self) -> Dict[str, Any]:
        rec = dict(self._recorded)
        self._recorded.clear()
        return rec


class Strategy(ABC):
    """Unified base class for beginner (10-line) and pro multi-asset strategies.

    Beginners can declare tunable parameters as plain class attributes::

        class MyTrend(Strategy):
            fast = 10
            slow = 30

            def on_bar(self, ctx):
                if ctx.cross_above(ctx.ma(self.fast), ctx.ma(self.slow)):
                    ctx.target_weight(0.9, reason="Golden cross")
                elif ctx.cross_below(ctx.ma(self.fast), ctx.ma(self.slow)):
                    ctx.sell_all(reason="Death cross")

    Advanced users may optionally define ``params_model: type[BaseModel]`` for
    strict schema validation and return ``list[OrderIntent]`` from ``on_bar``.
    """

    name: str = ""
    description: str = ""
    params_model: Optional[Type[BaseModel]] = None

    def __init__(self, **params: Any) -> None:
        defaults = self._discover_default_params()
        merged = {**defaults, **params}

        if self.params_model is not None:
            validated = self.params_model(**merged)
            self.params: Optional[BaseModel] = validated
            for k, v in validated.model_dump().items():
                setattr(self, k, v)
        else:
            self.params = None
            for k, v in merged.items():
                setattr(self, k, v)

        if not self.name:
            self.name = self.__class__.__name__

    @classmethod
    def _discover_default_params(cls) -> Dict[str, Any]:
        """Introspect primitive class attributes as tunable strategy parameters."""
        if cls.params_model is not None:
            return cls.params_model().model_dump()

        discovered: Dict[str, Any] = {}
        for base in reversed(cls.__mro__):
            if base in (Strategy, ABC, object):
                continue
            for key, value in base.__dict__.items():
                if (
                    key.startswith("_")
                    or key in _RESERVED_STRATEGY_ATTRS
                    or callable(value)
                    or isinstance(value, (classmethod, staticmethod, property))
                ):
                    continue
                if isinstance(value, _PRIMITIVE_PARAM_TYPES):
                    discovered[key] = value
        return discovered

    def get_params(self) -> Dict[str, Any]:
        """Return current tunable parameter dictionary."""
        if self.params is not None:
            return self.params.model_dump()
        keys = self._discover_default_params().keys()
        return {k: getattr(self, k) for k in keys}

    def clone_with_params(self, **overrides: Any) -> "Strategy":
        """Create a fresh clean instance with overridden parameters (for sensitivity/OOS sweeps)."""
        merged = {**self.get_params(), **overrides}
        try:
            return self.__class__(**merged)
        except Exception as exc:
            raise StrategyError(
                f"Failed to instantiate '{self.__class__.__name__}' with params {merged}: {exc}"
            ) from exc

    def on_start(self, ctx: StrategyContext) -> None:
        """Optional lifecycle hook invoked once before the first bar."""

    @abstractmethod
    def on_bar(self, ctx: StrategyContext) -> Optional[List[OrderIntent]]:
        """Evaluate the current PIT bar and emit orders via ``ctx`` or returned list."""

    def on_fill(self, fill: Fill, ctx: StrategyContext) -> None:
        """Optional lifecycle hook invoked after each executed fill."""

    def on_end(self, ctx: StrategyContext) -> None:
        """Optional lifecycle hook invoked once after the final bar."""
