# yquant/strategy/indicators.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""PIT-safe technical indicators and scalar-friendly :class:`IndicatorValue`.

All calculations accept strictly sliced PIT DataFrames/Series produced by
:class:`~yquant.data.panel.PITView` so strategies cannot accidentally peek at
future bars. Returning :class:`IndicatorValue` lets beginners write both
natural scalar comparisons (``if ctx.rsi(14) < 30:``) AND clean crossover checks
(``if ctx.cross_above(ctx.ma(10), ctx.ma(30)):``) without hitting pandas
``Series truth value is ambiguous`` errors.
"""

from __future__ import annotations

import math
from typing import Optional, Tuple, Union

import numpy as np
import pandas as pd


class IndicatorValue:
    """Scalar-behaving indicator reading carrying both current and previous values.

    Acts like a float in comparisons, arithmetic, and ``ctx.record()`` logging,
    while also preserving ``prev`` and the underlying PIT ``series`` for
    ``cross_above`` / ``cross_below`` detection.
    """

    def __init__(
        self,
        value: float,
        prev: Optional[float] = None,
        series: Optional[pd.Series] = None,
    ) -> None:
        self.value = float(value) if value is not None else float("nan")
        self.prev = float(prev) if prev is not None else float("nan")
        self.series = series

    @property
    def is_ready(self) -> bool:
        """Return True when the current indicator value is finite (non-NaN)."""
        return math.isfinite(self.value)

    def to_json_scalar(self) -> Optional[float]:
        """Return a rounded float or ``None`` when uninitialized/NaN."""
        return round(self.value, 6) if self.is_ready else None

    def _other_val(self, other: object) -> float:
        if isinstance(other, IndicatorValue):
            return other.value
        return float(other)  # type: ignore[arg-type]

    def __float__(self) -> float:
        return self.value

    def __bool__(self) -> bool:
        return self.is_ready and self.value != 0.0

    def __lt__(self, other: object) -> bool:
        o = self._other_val(other)
        return self.is_ready and math.isfinite(o) and self.value < o

    def __le__(self, other: object) -> bool:
        o = self._other_val(other)
        return self.is_ready and math.isfinite(o) and self.value <= o

    def __gt__(self, other: object) -> bool:
        o = self._other_val(other)
        return self.is_ready and math.isfinite(o) and self.value > o

    def __ge__(self, other: object) -> bool:
        o = self._other_val(other)
        return self.is_ready and math.isfinite(o) and self.value >= o

    def __add__(self, other: object) -> float:
        return self.value + self._other_val(other)

    def __radd__(self, other: object) -> float:
        return self._other_val(other) + self.value

    def __sub__(self, other: object) -> float:
        return self.value - self._other_val(other)

    def __rsub__(self, other: object) -> float:
        return self._other_val(other) - self.value

    def __mul__(self, other: object) -> float:
        return self.value * self._other_val(other)

    def __rmul__(self, other: object) -> float:
        return self._other_val(other) * self.value

    def __truediv__(self, other: object) -> float:
        denom = self._other_val(other)
        return self.value / denom if denom != 0.0 else float("nan")

    def __repr__(self) -> str:
        return f"IndicatorValue({self.value:.4f})" if self.is_ready else "IndicatorValue(nan)"

    def __format__(self, format_spec: str) -> str:
        return format(self.value, format_spec)


def _wrap_series(series: pd.Series) -> IndicatorValue:
    if series is None or series.empty:
        return IndicatorValue(float("nan"), float("nan"), series)
    cur = float(series.iloc[-1]) if not pd.isna(series.iloc[-1]) else float("nan")
    prev = (
        float(series.iloc[-2])
        if len(series) >= 2 and not pd.isna(series.iloc[-2])
        else float("nan")
    )
    return IndicatorValue(cur, prev, series)


def sma(closes: pd.Series, window: int) -> IndicatorValue:
    """Compute N-period Simple Moving Average (requires full *window* bars)."""
    if window <= 0 or len(closes) < window:
        return IndicatorValue(float("nan"))
    series = closes.astype(np.float64).rolling(window=window, min_periods=window).mean()
    return _wrap_series(series)


def ema(closes: pd.Series, window: int) -> IndicatorValue:
    """Compute N-period Exponential Moving Average."""
    if window <= 0 or len(closes) < window:
        return IndicatorValue(float("nan"))
    series = closes.astype(np.float64).ewm(span=window, adjust=False, min_periods=window).mean()
    return _wrap_series(series)


def rsi(closes: pd.Series, window: int = 14) -> IndicatorValue:
    """Compute N-period Relative Strength Index (0..100)."""
    if window <= 0 or len(closes) < window + 1:
        return IndicatorValue(float("nan"))
    s = closes.astype(np.float64)
    delta = s.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1.0 / window, min_periods=window, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1.0 / window, min_periods=window, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    rsi_series = 100.0 - (100.0 / (1.0 + rs))
    rsi_series = rsi_series.where(avg_loss > 0.0, 100.0)
    rsi_series = rsi_series.where((avg_gain > 0.0) | (avg_loss > 0.0), 50.0)
    return _wrap_series(rsi_series)


def bollinger(
    closes: pd.Series,
    window: int = 20,
    num_std: float = 2.0,
) -> Tuple[IndicatorValue, IndicatorValue, IndicatorValue]:
    """Compute Bollinger Bands returning ``(upper, mid, lower)``."""
    if window <= 1 or len(closes) < window:
        nan = IndicatorValue(float("nan"))
        return nan, nan, nan
    s = closes.astype(np.float64)
    mid = s.rolling(window=window, min_periods=window).mean()
    std = s.rolling(window=window, min_periods=window).std(ddof=0)
    upper = mid + num_std * std
    lower = mid - num_std * std
    return _wrap_series(upper), _wrap_series(mid), _wrap_series(lower)


def atr(df: pd.DataFrame, window: int = 14) -> IndicatorValue:
    """Compute N-period Average True Range from PIT OHLCV DataFrame."""
    if window <= 0 or len(df) < window + 1:
        return IndicatorValue(float("nan"))
    high = df["high"].astype(np.float64)
    low = df["low"].astype(np.float64)
    prev_close = df["close"].astype(np.float64).shift(1)
    tr = pd.concat(
        [
            (high - low).abs(),
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    series = tr.rolling(window=window, min_periods=window).mean()
    return _wrap_series(series)


def roc(closes: pd.Series, window: int = 10) -> IndicatorValue:
    """Compute N-period percentage rate of change (momentum)."""
    if window <= 0 or len(closes) < window + 1:
        return IndicatorValue(float("nan"))
    s = closes.astype(np.float64)
    series = s.pct_change(periods=window) * 100.0
    return _wrap_series(series)


def rolling_volatility(closes: pd.Series, window: int = 20) -> IndicatorValue:
    """Compute annualized percentage rolling volatility over *window* daily returns."""
    if window <= 1 or len(closes) < window + 1:
        return IndicatorValue(float("nan"))
    rets = closes.astype(np.float64).pct_change()
    series = rets.rolling(window=window, min_periods=window).std(ddof=1) * math.sqrt(252.0) * 100.0
    return _wrap_series(series)


def _pair_values(
    item: Union[IndicatorValue, pd.Series, float, int]
) -> Tuple[float, float]:
    if isinstance(item, IndicatorValue):
        return item.prev, item.value
    if isinstance(item, pd.Series):
        if len(item) < 2:
            return float("nan"), float("nan")
        return float(item.iloc[-2]), float(item.iloc[-1])
    val = float(item)
    return val, val


def cross_above(
    fast: Union[IndicatorValue, pd.Series, float, int],
    slow: Union[IndicatorValue, pd.Series, float, int],
) -> bool:
    """Return True when *fast* crossed above *slow* on the current bar."""
    f_prev, f_cur = _pair_values(fast)
    s_prev, s_cur = _pair_values(slow)
    if not all(math.isfinite(x) for x in (f_prev, f_cur, s_prev, s_cur)):
        return False
    return f_prev <= s_prev and f_cur > s_cur


def cross_below(
    fast: Union[IndicatorValue, pd.Series, float, int],
    slow: Union[IndicatorValue, pd.Series, float, int],
) -> bool:
    """Return True when *fast* crossed below *slow* on the current bar."""
    f_prev, f_cur = _pair_values(fast)
    s_prev, s_cur = _pair_values(slow)
    if not all(math.isfinite(x) for x in (f_prev, f_cur, s_prev, s_cur)):
        return False
    return f_prev >= s_prev and f_cur < s_cur
