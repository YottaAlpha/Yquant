# examples/private_strategy_example.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Open Engine, Private Alpha: standalone multi-asset strategy with PIT SEC filings."""

import yquant as yq


class PrivateSwingRotation(yq.Strategy):
    """Multi-asset momentum rotation illustrating PIT SEC filing awareness.

    Keep files like this in your own private directory and load them cleanly via:
        yquant diagnose /path/to/private_strategy_example.py --symbols us:AAPL,us:MSFT,us:NVDA
    """

    name = "private_swing_rotation"
    lookback = 20
    top_k = 2
    rebalance_days = 10

    def on_start(self, ctx):
        self._step = 0

    def on_bar(self, ctx):
        self._step += 1
        if self._step % self.rebalance_days != 0:
            return

        ranked = []
        for asset in ctx.universe:
            mom = ctx.roc(self.lookback, asset)
            # PIT-safe filings: ONLY disclosures with filing_date <= ctx.now are visible.
            recent_filings = ctx.filings(asset, form_types=["10-K", "10-Q"])
            if mom.is_ready:
                ranked.append((float(mom), len(recent_filings), asset))

        ranked.sort(key=lambda row: row[0], reverse=True)
        winners = [asset for score, _, asset in ranked[: self.top_k] if score > 0]
        winner_set = set(winners)

        for asset in ctx.universe:
            if asset not in winner_set and ctx.has_position(asset):
                ctx.sell_all(asset, reason="Rotated out of top momentum")

        if winners:
            weight = 0.90 / len(winners)
            for asset in winners:
                ctx.target_weight(weight, asset, reason="Top momentum leader")


if __name__ == "__main__":
    result, report = yq.diagnose(
        PrivateSwingRotation(),
        symbols=["us:AAPL", "us:MSFT", "us:NVDA"],
        start="2024-01-02",
        end="2025-06-30",
        profile="us_small_cash",
        use_mock=True,
    )
    print(report.summary())
