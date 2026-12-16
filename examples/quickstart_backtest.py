# examples/quickstart_backtest.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Lesson 1: 10-line beginner strategy + one-line 7-point pitfall diagnostic."""

import yquant as yq


class MyFirstTrend(yq.Strategy):
    """Dual moving average crossover strategy with RSI overbought filter."""

    name = "my_first_trend"
    fast = 10
    slow = 30
    max_rsi = 75.0

    def on_bar(self, ctx):
        ma_fast = ctx.ma(self.fast)
        ma_slow = ctx.ma(self.slow)
        rsi_val = ctx.rsi(14)
        ctx.record(ma_fast=ma_fast, ma_slow=ma_slow, rsi=rsi_val)

        if ctx.cross_above(ma_fast, ma_slow) and rsi_val < self.max_rsi:
            ctx.target_weight(0.85, reason="Golden cross with healthy RSI")
        elif ctx.cross_below(ma_fast, ma_slow) and ctx.has_position():
            ctx.sell_all(reason="Death cross exit")


if __name__ == "__main__":
    # Set use_mock=False to fetch live historical OHLCV automatically via Yquoter!
    result, report = yq.diagnose(
        MyFirstTrend(),
        symbols="us:AAPL",
        start="2024-01-02",
        end="2025-06-30",
        profile="us_small_cash",
        use_mock=True,
    )
    print(report.summary())
