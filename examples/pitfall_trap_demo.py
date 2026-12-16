# examples/pitfall_trap_demo.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Lesson 3: Watch Yquant's Dynamic Prefix-Invariance detector catch look-ahead bias."""

import yquant as yq


class IntentionalLookAheadTrap(yq.Strategy):
    """Deliberately flawed strategy peeking at the end-of-sample price."""

    name = "intentional_lookahead_trap"

    def on_bar(self, ctx):
        # ANTI-PATTERN: accessing private full panel leaks future prices!
        full_df = ctx._pit._panel._dfs[ctx.universe[0]]
        future_final = float(full_df["close"].iloc[-1])
        if ctx.close < future_final * 0.95 and not ctx.has_position():
            ctx.target_weight(0.95, reason="Cheated using future final price")
        elif ctx.close >= future_final and ctx.has_position():
            ctx.sell_all(reason="Exited at known future peak")


if __name__ == "__main__":
    _, report = yq.diagnose(
        IntentionalLookAheadTrap(),
        symbols="us:AAPL",
        start="2024-01-02",
        end="2025-06-30",
        profile="us_small_cash",
        use_mock=True,
    )
    print(report.summary())
