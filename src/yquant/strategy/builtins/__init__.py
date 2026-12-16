# yquant/strategy/builtins/__init__.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Built-in beginner-friendly reference strategies."""

from yquant.strategy.builtins.momentum_rotation import MomentumRotationStrategy
from yquant.strategy.builtins.rsi_reversion import RSIReversionStrategy
from yquant.strategy.builtins.sma_cross import SMACrossStrategy

__all__ = [
    "SMACrossStrategy",
    "RSIReversionStrategy",
    "MomentumRotationStrategy",
]
