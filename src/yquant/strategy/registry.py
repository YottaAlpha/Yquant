# yquant/strategy/registry.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Strategy registry supporting built-ins, entry points, local files, and scaffolding."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any, Dict, List, Optional, Type, Union

from yquant.core.exceptions import StrategyError
from yquant.core.registry import PluginRegistry
from yquant.strategy.base import Strategy
from yquant.strategy.builtins import (
    MomentumRotationStrategy,
    RSIReversionStrategy,
    SMACrossStrategy,
)
from yquant.strategy.safety import ASTSafetyGate

_STRATEGY_REGISTRY: PluginRegistry[Type[Strategy]] = PluginRegistry(
    group="yquant.strategies",
    instantiate=False,
)


def _register_builtins() -> None:
    for cls in (SMACrossStrategy, RSIReversionStrategy, MomentumRotationStrategy):
        _STRATEGY_REGISTRY.register(cls.name, cls, overwrite=True)


_register_builtins()


def register_strategy(strategy_cls: Type[Strategy], *, name: Optional[str] = None) -> None:
    """Register a custom :class:`Strategy` subclass."""
    key = name or strategy_cls.name or strategy_cls.__name__
    _STRATEGY_REGISTRY.register(key, strategy_cls, overwrite=True)


def list_strategies() -> List[Dict[str, Any]]:
    """Return metadata and default parameters for all registered strategies."""
    items: List[Dict[str, Any]] = []
    for key, cls in sorted(_STRATEGY_REGISTRY.items().items()):
        items.append(
            {
                "name": key,
                "class_name": cls.__name__,
                "description": cls.description,
                "default_params": cls._discover_default_params(),
            }
        )
    return items


def load_strategy_from_file(
    file_spec: str,
    *,
    params: Optional[Dict[str, Any]] = None,
    verify_safety: bool = False,
) -> Strategy:
    """Load a private local strategy from ``path/to/file.py[:ClassName]``.

    Args:
        file_spec: File path optionally suffixed with ``:ClassName``.
        params: Optional keyword parameters passed to the strategy constructor.
        verify_safety: If True, runs :class:`ASTSafetyGate` before executing file code.
    """
    class_name: Optional[str] = None
    path_str = file_spec.strip()
    # Handle Windows drive letters (e.g. C:\foo\bar.py:MyStrat) safely.
    if ":" in path_str:
        head, tail = path_str.rsplit(":", 1)
        if head.lower().endswith(".py") and tail and "/" not in tail and "\\" not in tail:
            path_str = head
            class_name = tail

    file_path = Path(path_str).expanduser().resolve()
    if not file_path.is_file():
        raise StrategyError(f"Strategy file not found: {file_path}")

    source = file_path.read_text(encoding="utf-8")
    if verify_safety:
        cls = ASTSafetyGate().load_strategy_class(source, class_name=class_name)
        return cls(**(params or {}))

    spec = importlib.util.spec_from_file_location(f"yquant_ext_{file_path.stem}", file_path)
    if spec is None or spec.loader is None:
        raise StrategyError(f"Could not import strategy module from {file_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    candidates: Dict[str, Type[Strategy]] = {}
    for attr_name in dir(module):
        obj = getattr(module, attr_name)
        if (
            isinstance(obj, type)
            and issubclass(obj, Strategy)
            and obj is not Strategy
            and not getattr(obj, "__abstractmethods__", None)
            and obj.__module__ == module.__name__
        ):
            candidates[attr_name] = obj

    if not candidates:
        raise StrategyError(f"No concrete Strategy subclass found in {file_path}")

    if class_name:
        if class_name not in candidates:
            raise StrategyError(
                f"Class '{class_name}' not found in {file_path}. Available: {sorted(candidates)}"
            )
        chosen = candidates[class_name]
    else:
        chosen = candidates[sorted(candidates)[0]]
    return chosen(**(params or {}))


def resolve_strategy(
    strategy: Union[str, Strategy, Type[Strategy]],
    *,
    params: Optional[Dict[str, Any]] = None,
    verify_safety: bool = False,
) -> Strategy:
    """Resolve a strategy instance, class, registry name, or local ``.py`` path."""
    if isinstance(strategy, Strategy):
        return strategy.clone_with_params(**params) if params else strategy
    if isinstance(strategy, type) and issubclass(strategy, Strategy):
        return strategy(**(params or {}))
    if isinstance(strategy, str):
        text = strategy.strip()
        if ".py" in text.lower():
            return load_strategy_from_file(text, params=params, verify_safety=verify_safety)
        try:
            cls = _STRATEGY_REGISTRY.get(text)
            return cls(**(params or {}))
        except KeyError as exc:
            raise StrategyError(str(exc)) from exc
    raise StrategyError(f"Unsupported strategy specification: {strategy!r}")


def render_strategy_template(class_name: str, template: str = "sma_cross") -> str:
    """Generate a heavily commented standalone Python strategy starter file for beginners."""
    safe_cls = "".join(ch for ch in class_name if ch.isalnum() or ch == "_") or "MyStrategy"
    if not safe_cls[0].isalpha():
        safe_cls = f"Strategy_{safe_cls}"

    tpl = template.strip().lower()
    if tpl == "rsi_reversion":
        return f'''"""Starter RSI mean-reversion strategy generated by Yquant.

Run a quick backtest + 7-point pitfall diagnostic:
    yquant diagnose {safe_cls.lower()}.py --symbols us:AAPL --start 2024-01-01 --profile us_small_cash
"""

import yquant as yq


class {safe_cls}(yq.Strategy):
    """Buy oversold RSI dips and exit when momentum recovers."""

    name = "{safe_cls.lower()}"
    description = "Custom RSI mean-reversion starter strategy."

    # Plain class attributes are automatically detected for parameter sensitivity checks!
    rsi_window = 14
    oversold = 32.0
    overbought = 65.0
    weight = 0.85

    def on_bar(self, ctx):
        rsi = ctx.rsi(self.rsi_window)
        # Log indicator readings so you can inspect why each bar did or did not trade.
        ctx.record(rsi=rsi, close=ctx.close)

        if not rsi.is_ready:
            return

        if rsi < self.oversold and not ctx.has_position():
            ctx.target_weight(self.weight, reason=f"RSI oversold ({{rsi:.1f}})")
        elif rsi > self.overbought and ctx.has_position():
            ctx.sell_all(reason=f"RSI recovered ({{rsi:.1f}})")
'''

    if tpl == "momentum_rotation":
        return f'''"""Starter multi-asset momentum rotation strategy generated by Yquant.

Run across multiple symbols:
    yquant diagnose {safe_cls.lower()}.py --symbols us:AAPL,us:MSFT,us:NVDA --start 2024-01-01 --profile us_small_cash
"""

import yquant as yq


class {safe_cls}(yq.Strategy):
    """Periodically rotate capital into the strongest positive-momentum assets."""

    name = "{safe_cls.lower()}"
    description = "Custom multi-asset momentum rotation starter strategy."

    lookback = 20
    top_k = 2
    rebalance_days = 10
    max_weight = 0.90

    def on_start(self, ctx):
        self._bars = 0

    def on_bar(self, ctx):
        self._bars += 1
        if self._bars % self.rebalance_days != 0:
            return

        ranked = []
        for asset in ctx.universe:
            mom = ctx.roc(self.lookback, asset)
            if mom.is_ready:
                ranked.append((float(mom), asset))

        ranked.sort(key=lambda x: x[0], reverse=True)
        winners = [asset for score, asset in ranked[: self.top_k] if score > 0]
        winner_set = set(winners)
        ctx.record(winners=[a.canonical for a in winners])

        for asset in ctx.universe:
            if asset not in winner_set and ctx.has_position(asset):
                ctx.sell_all(asset, reason="Exited momentum top-K")

        if winners:
            per_w = self.max_weight / len(winners)
            for asset in winners:
                ctx.target_weight(per_w, asset, reason="Top momentum leader")
'''

    # Default: sma_cross
    return f'''"""Starter dual moving-average crossover strategy generated by Yquant.

Run a quick backtest + 7-point pitfall diagnostic:
    yquant diagnose {safe_cls.lower()}.py --symbols us:AAPL --start 2024-01-01 --profile us_small_cash
"""

import yquant as yq


class {safe_cls}(yq.Strategy):
    """Buy when the fast moving average crosses above the slow moving average."""

    name = "{safe_cls.lower()}"
    description = "Custom dual SMA crossover starter strategy."

    # Plain class attributes are automatically detected for parameter sensitivity checks!
    fast = 10
    slow = 30
    weight = 0.85

    def on_bar(self, ctx):
        ma_fast = ctx.ma(self.fast)
        ma_slow = ctx.ma(self.slow)
        # Log indicator readings so you can inspect why each bar did or did not trade.
        ctx.record(ma_fast=ma_fast, ma_slow=ma_slow, close=ctx.close)

        if ctx.cross_above(ma_fast, ma_slow):
            ctx.target_weight(self.weight, reason=f"SMA{{self.fast}} crossed above SMA{{self.slow}}")
        elif ctx.cross_below(ma_fast, ma_slow) and ctx.has_position():
            ctx.sell_all(reason=f"SMA{{self.fast}} crossed below SMA{{self.slow}}")
'''
