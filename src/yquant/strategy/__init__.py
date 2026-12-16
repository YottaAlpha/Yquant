# yquant/strategy/__init__.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Layer 4 progressive Strategy contract, PIT indicators, ASTSafetyGate, and templates."""

from yquant.strategy.base import Strategy, StrategyContext
from yquant.strategy.builtins import (
    MomentumRotationStrategy,
    RSIReversionStrategy,
    SMACrossStrategy,
)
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
from yquant.strategy.registry import (
    list_strategies,
    load_strategy_from_file,
    register_strategy,
    render_strategy_template,
    resolve_strategy,
)
from yquant.strategy.safety import ASTSafetyGate, SafetyReport, SafetyViolation

__all__ = [
    "Strategy",
    "StrategyContext",
    "IndicatorValue",
    "sma",
    "ema",
    "rsi",
    "bollinger",
    "atr",
    "roc",
    "rolling_volatility",
    "cross_above",
    "cross_below",
    "ASTSafetyGate",
    "SafetyReport",
    "SafetyViolation",
    "SMACrossStrategy",
    "RSIReversionStrategy",
    "MomentumRotationStrategy",
    "register_strategy",
    "list_strategies",
    "load_strategy_from_file",
    "resolve_strategy",
    "render_strategy_template",
]
