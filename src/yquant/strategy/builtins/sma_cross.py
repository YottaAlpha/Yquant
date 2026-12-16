# yquant/strategy/builtins/sma_cross.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Beginner-friendly Dual Moving Average Crossover trend strategy."""

from __future__ import annotations

from yquant.strategy.base import Strategy, StrategyContext


class SMACrossStrategy(Strategy):
    """Simple Moving Average (SMA) crossover trend-following strategy.

    Buys when the fast moving average crosses above the slow moving average
    and exits to cash when it crosses below. Works on single or multi-asset
    universes by allocating ``weight / len(universe)`` per asset.
    """

    name = "sma_cross"
    description = "Dual SMA crossover trend strategy (buy golden cross, exit death cross)."

    fast: int = 10
    slow: int = 30
    weight: float = 0.90

    def on_bar(self, ctx: StrategyContext) -> None:
        if self.fast >= self.slow:
            return
        per_asset_weight = self.weight / max(1, len(ctx.universe))

        for asset in ctx.universe:
            ma_fast = ctx.ma(int(self.fast), asset)
            ma_slow = ctx.ma(int(self.slow), asset)
            if len(ctx.universe) == 1:
                ctx.record(ma_fast=ma_fast, ma_slow=ma_slow)

            if ctx.cross_above(ma_fast, ma_slow):
                ctx.target_weight(
                    per_asset_weight,
                    asset,
                    reason=f"SMA{self.fast} ({ma_fast:.2f}) crossed above SMA{self.slow} ({ma_slow:.2f})",
                )
            elif ctx.cross_below(ma_fast, ma_slow) and ctx.has_position(asset):
                ctx.sell_all(
                    asset,
                    reason=f"SMA{self.fast} ({ma_fast:.2f}) crossed below SMA{self.slow} ({ma_slow:.2f})",
                )
