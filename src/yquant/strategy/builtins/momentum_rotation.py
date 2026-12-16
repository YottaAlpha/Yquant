# yquant/strategy/builtins/momentum_rotation.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Multi-asset Cross-Sectional Momentum Rotation strategy."""

from __future__ import annotations

from typing import List, Tuple

from yquant.core.models import AssetId
from yquant.strategy.base import Strategy, StrategyContext


class MomentumRotationStrategy(Strategy):
    """Rotates periodically into the top-K assets with strongest positive momentum.

    Naturally suited to low-turnover US small cash (T+1 / GFV-safe) and China
    A-share T+1 accounts because rebalancing only triggers every ``rebalance_days``.
    """

    name = "momentum_rotation"
    description = "Periodic cross-sectional momentum rotation into top-K positive performers."

    lookback: int = 20
    top_k: int = 2
    rebalance_days: int = 10
    max_weight: float = 0.90

    def on_start(self, ctx: StrategyContext) -> None:
        self._bar_count = 0

    def on_bar(self, ctx: StrategyContext) -> None:
        self._bar_count = getattr(self, "_bar_count", 0) + 1
        if self._bar_count % max(1, int(self.rebalance_days)) != 0:
            return

        scored: List[Tuple[float, AssetId]] = []
        for asset in ctx.universe:
            mom = ctx.roc(int(self.lookback), asset)
            if mom.is_ready:
                scored.append((float(mom), asset))

        if not scored:
            return

        scored.sort(key=lambda item: item[0], reverse=True)
        winners = [asset for score, asset in scored[: max(1, int(self.top_k))] if score > 0.0]
        winner_set = set(winners)

        ctx.record(top_winners=[a.canonical for a in winners])

        # Exit positions that dropped out of top-K or turned negative momentum.
        for asset in ctx.universe:
            if asset not in winner_set and ctx.has_position(asset):
                ctx.sell_all(asset, reason="Dropped out of positive top-K momentum ranking")

        if not winners:
            return

        target_w = self.max_weight / len(winners)
        for asset in winners:
            ctx.target_weight(
                target_w,
                asset,
                reason=f"Top-{self.top_k} {self.lookback}d momentum leader",
            )
