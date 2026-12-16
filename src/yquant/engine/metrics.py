# yquant/engine/metrics.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Quantitative performance metrics, Buy & Hold benchmark, and Deflated Sharpe Ratio."""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from yquant.core.models import Fill, NAVSnapshot, PerformanceMetrics, Side
from yquant.data.panel import MarketDataPanel


def _norm_cdf(x: float) -> float:
    """Standard normal cumulative distribution function using stdlib ``math.erf``."""
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_ppf_approx(p: float) -> float:
    """Rational approximation of standard normal inverse CDF (Acklam's method)."""
    p = min(max(p, 1e-12), 1.0 - 1e-12)
    a = [-3.969683028665376e01, 2.209460984245205e02, -2.759285104469687e02,
         1.383577518672690e02, -3.066479806614716e01, 2.506628277459239e00]
    b = [-5.447609879822406e01, 1.615858368580409e02, -1.556989798598866e02,
         6.680131188771972e01, -1.328068155288572e01]
    c = [-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e00,
         -2.549732539343734e00, 4.374664141464968e00, 2.938163982698783e00]
    d = [7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e00,
         3.754408661907416e00]
    plow, phigh = 0.02425, 1.0 - 0.02425
    if p < plow:
        q = math.sqrt(-2.0 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
        )
    if p <= phigh:
        q = p - 0.5
        r = q * q
        return (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / (
            ((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0
        )
    q = math.sqrt(-2.0 * math.log(1.0 - p))
    return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
        (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
    )


def compute_deflated_sharpe_ratio(
    daily_returns: np.ndarray,
    annualized_sharpe: float,
    trials_count: int = 1,
) -> Optional[float]:
    """Compute Bailey & Lopez de Prado's Deflated Sharpe Ratio probability in [0, 1].

    Estimates the probability that the observed Sharpe ratio exceeds the
    expected maximum Sharpe ratio attainable purely by chance across
    *trials_count* independent strategy trials (anti-p-hacking adjustment).
    """
    n = len(daily_returns)
    if n < 10 or not math.isfinite(annualized_sharpe):
        return None

    sr_per_bar = annualized_sharpe / math.sqrt(252.0)
    std = float(np.std(daily_returns, ddof=1))
    if std <= 1e-12:
        return 0.0 if annualized_sharpe <= 0 else 1.0

    centered = (daily_returns - float(np.mean(daily_returns))) / std
    skew = float(np.mean(centered ** 3))
    kurt = float(np.mean(centered ** 4))

    # Expected maximum null Sharpe across N trials (Euler-Mascheroni approximation).
    n_trials = max(1, int(trials_count))
    if n_trials == 1:
        sr_benchmark = 0.0
    else:
        euler_gamma = 0.5772156649
        z1 = _norm_ppf_approx(1.0 - 1.0 / n_trials)
        z2 = _norm_ppf_approx(1.0 - 1.0 / (n_trials * math.e))
        # Scale expected max SR by conservative cross-trial SR dispersion (~0.5 / sqrt(252)).
        sr_std = 0.5 / math.sqrt(252.0)
        sr_benchmark = sr_std * ((1.0 - euler_gamma) * z1 + euler_gamma * z2)

    denom_sq = max(1e-9, 1.0 - skew * sr_per_bar + ((kurt - 1.0) / 4.0) * (sr_per_bar ** 2))
    z_stat = ((sr_per_bar - sr_benchmark) * math.sqrt(n - 1.0)) / math.sqrt(denom_sq)
    return round(_norm_cdf(z_stat), 4)


def compute_equal_weight_benchmark(
    panel: MarketDataPanel,
    initial_cash: float,
) -> Tuple[List[Dict[str, Any]], float]:
    """Build an equal-weight passive Buy & Hold benchmark equity curve across *panel*."""
    if not panel.dates:
        return [], 0.0

    first_bars = panel.bars_on(panel.dates[0])
    valid_assets = [a for a in panel.assets if a in first_bars and first_bars[a].close > 0]
    if not valid_assets:
        return [], 0.0

    per_alloc = initial_cash / len(valid_assets)
    shares = {a: per_alloc / first_bars[a].close for a in valid_assets}

    curve: List[Dict[str, Any]] = []
    for d in panel.dates:
        day_bars = panel.bars_on(d)
        val = sum(shares[a] * day_bars[a].close for a in valid_assets if a in day_bars)
        curve.append({"trade_date": d.isoformat(), "equity": round(val, 4)})

    final_eq = curve[-1]["equity"] if curve else initial_cash
    bench_ret_pct = ((final_eq / initial_cash) - 1.0) * 100.0 if initial_cash > 0 else 0.0
    return curve, round(bench_ret_pct, 4)


class MetricsCalculator:
    """Computes standardized quantitative performance metrics from backtest outputs."""

    @staticmethod
    def compute(
        *,
        equity_curve: Sequence[NAVSnapshot],
        fills: Sequence[Fill],
        initial_cash: float,
        benchmark_return_pct: float = 0.0,
        trials_count: int = 1,
    ) -> PerformanceMetrics:
        """Compute full :class:`PerformanceMetrics` including benchmark excess and DSR."""
        if not equity_curve:
            return PerformanceMetrics(
                benchmark_return_pct=round(benchmark_return_pct, 4),
                trials_count=trials_count,
            )

        equities = np.array([snap.equity for snap in equity_curve], dtype=np.float64)
        final_equity = float(equities[-1])
        total_ret = (final_equity / initial_cash - 1.0) if initial_cash > 0 else 0.0
        total_ret_pct = total_ret * 100.0

        n_days = len(equities)
        years = max(1.0 / 252.0, (n_days - 1) / 252.0) if n_days > 1 else 1.0 / 252.0
        cagr_pct = (
            ((max(1e-9, final_equity / initial_cash) ** (1.0 / years)) - 1.0) * 100.0
            if initial_cash > 0 and n_days > 1
            else total_ret_pct
        )

        # Daily returns computed on consecutive mark-to-market equity values.
        if n_days > 1:
            daily_rets = np.diff(equities) / np.maximum(equities[:-1], 1e-9)
        else:
            daily_rets = np.array([], dtype=np.float64)

        ann_vol = float(np.std(daily_rets, ddof=1) * math.sqrt(252.0)) if len(daily_rets) > 1 else 0.0
        mean_ret = float(np.mean(daily_rets)) if len(daily_rets) > 0 else 0.0
        sharpe = (
            (mean_ret / (float(np.std(daily_rets, ddof=1)))) * math.sqrt(252.0)
            if len(daily_rets) > 1 and float(np.std(daily_rets, ddof=1)) > 1e-12
            else 0.0
        )

        downside = daily_rets[daily_rets < 0.0]
        downside_std = float(np.sqrt(np.mean(downside ** 2))) if len(downside) > 0 else 0.0
        sortino = (
            (mean_ret / downside_std) * math.sqrt(252.0)
            if downside_std > 1e-12
            else (sharpe if sharpe > 0 else 0.0)
        )

        # Max drawdown & max underwater duration (in trading bars).
        running_peak = np.maximum.accumulate(equities)
        drawdowns = (running_peak - equities) / np.maximum(running_peak, 1e-9)
        max_dd_pct = float(np.max(drawdowns) * 100.0) if len(drawdowns) > 0 else 0.0

        max_dd_dur = 0
        cur_dur = 0
        for dd in drawdowns:
            if dd > 1e-9:
                cur_dur += 1
                max_dd_dur = max(max_dd_dur, cur_dur)
            else:
                cur_dur = 0

        calmar = (cagr_pct / max_dd_pct) if max_dd_pct > 1e-6 else 0.0

        # Trade & friction statistics.
        sell_fills = [f for f in fills if f.side == Side.SELL]
        wins = [f.realized_pnl for f in sell_fills if f.realized_pnl > 0.0]
        losses = [abs(f.realized_pnl) for f in sell_fills if f.realized_pnl < 0.0]
        closed_trades = len(sell_fills)
        win_rate_pct = (len(wins) / closed_trades * 100.0) if closed_trades > 0 else 0.0
        gross_win = sum(wins)
        gross_loss = sum(losses)
        profit_factor = (
            (gross_win / gross_loss)
            if gross_loss > 1e-9
            else (99.0 if gross_win > 0 else 0.0)
        )

        total_fees = sum(f.commission + f.tax + f.regulatory_fee for f in fills)
        total_slippage = sum(f.slippage_cost for f in fills)
        avg_equity = float(np.mean(equities)) if len(equities) > 0 else initial_cash
        traded_notional = sum(f.gross_amount for f in fills)
        turnover = (traded_notional / avg_equity) if avg_equity > 0 else 0.0
        fee_drag_pct = ((total_fees + total_slippage) / initial_cash * 100.0) if initial_cash > 0 else 0.0

        dsr = compute_deflated_sharpe_ratio(daily_rets, sharpe, trials_count=trials_count)

        return PerformanceMetrics(
            total_return_pct=round(total_ret_pct, 4),
            cagr_pct=round(cagr_pct, 4),
            annualized_volatility_pct=round(ann_vol * 100.0, 4),
            sharpe_ratio=round(sharpe, 4),
            sortino_ratio=round(sortino, 4),
            calmar_ratio=round(calmar, 4),
            max_drawdown_pct=round(max_dd_pct, 4),
            max_drawdown_duration_days=max_dd_dur,
            win_rate_pct=round(win_rate_pct, 2),
            profit_factor=round(profit_factor, 4),
            total_trades=len(fills),
            closed_trades=closed_trades,
            turnover_ratio=round(turnover, 4),
            total_fees=round(total_fees, 4),
            total_slippage=round(total_slippage, 4),
            fee_drag_pct=round(fee_drag_pct, 4),
            benchmark_return_pct=round(benchmark_return_pct, 4),
            excess_return_pct=round(total_ret_pct - benchmark_return_pct, 4),
            deflated_sharpe_ratio=dsr,
            trials_count=trials_count,
        )
