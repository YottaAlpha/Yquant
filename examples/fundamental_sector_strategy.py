# examples/fundamental_sector_strategy.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Hybrid Fundamental + Technical + Yquoter Sector-Cap Risk Gate example."""

import yquant as yq


class QualityTrendWithSectorCap(yq.Strategy):
    """Combines PIT Yquoter financials (positive net income) with SMA trend & sector risk cap."""

    name = "quality_trend_sector_cap"
    fast = 10
    slow = 30

    def on_bar(self, ctx):
        per_w = 0.45
        for asset in ctx.universe:
            # Strict PIT check: only financial statements disclosed ON OR BEFORE ctx.now are visible.
            fin = ctx.latest_financial(asset)
            is_profitable = True if fin is None else ((fin.net_income or 0.0) > 0.0)

            ma_f = ctx.ma(self.fast, asset)
            ma_s = ctx.ma(self.slow, asset)
            if ctx.cross_above(ma_f, ma_s) and is_profitable:
                ctx.target_weight(
                    per_w,
                    asset,
                    reason=f"Golden cross + profitable ({ctx.industry(asset)})",
                )
            elif ctx.cross_below(ma_f, ma_s) and ctx.has_position(asset):
                ctx.sell_all(asset, reason="Death cross exit")


if __name__ == "__main__":
    # AAPL & MSFT share the Technology industry; max_industry_weight=0.50 automatically caps combined Tech exposure!
    cfg = yq.BacktestConfig(
        profile_name="us_small_cash",
        initial_cash=10_000.0,
        max_position_weight=0.45,
        max_industry_weight=0.50,
    )
    _, report = yq.diagnose(
        QualityTrendWithSectorCap(),
        symbols=["us:AAPL", "us:MSFT", "us:JPM"],
        start="2024-01-02",
        end="2025-06-30",
        config=cfg,
        use_mock=True,
    )
    print(report.summary())
