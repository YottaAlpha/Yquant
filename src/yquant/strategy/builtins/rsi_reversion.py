# yquant/strategy/builtins/rsi_reversion.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Beginner-friendly RSI Mean-Reversion strategy."""

from __future__ import annotations

from yquant.strategy.base import Strategy, StrategyContext


class RSIReversionStrategy(Strategy):
    """Mean-reversion strategy entering on oversold RSI and exiting on recovery."""

    name = "rsi_reversion"
    description = "Buy when RSI falls below oversold threshold and exit when RSI rebounds."

    rsi_window: int = 14
    oversold: float = 32.0
    overbought: float = 65.0
    weight: float = 0.90

    def on_bar(self, ctx: StrategyContext) -> None:
        per_asset_weight = self.weight / max(1, len(ctx.universe))

        for asset in ctx.universe:
            val = ctx.rsi(int(self.rsi_window), asset)
            if len(ctx.universe) == 1:
                ctx.record(rsi=val)
            if not val.is_ready:
                continue

            if val < self.oversold and not ctx.has_position(asset):
                ctx.target_weight(
                    per_asset_weight,
                    asset,
                    reason=f"RSI{self.rsi_window} oversold at {val:.1f} (< {self.oversold})",
                )
            elif val > self.overbought and ctx.has_position(asset):
                ctx.sell_all(
                    asset,
                    reason=f"RSI{self.rsi_window} rebounded to {val:.1f} (> {self.overbought})",
                )
