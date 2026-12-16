# yquant/profiles/base.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Abstract base class for pluggable cross-market account & trading profiles."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import date, timedelta
import math
from typing import Optional, Tuple

from yquant.core.models import AssetId, Bar, CostBreakdown, ProfileDescriptor, Side


def add_business_days(start: date, n_days: int) -> date:
    """Advance *start* by *n_days* weekday business days (Mon–Fri)."""
    if n_days <= 0:
        return start
    current = start
    added = 0
    while added < n_days:
        current += timedelta(days=1)
        if current.weekday() < 5:
            added += 1
    return current


class MarketAccountProfile(ABC):
    """Pluggable market microstructure and account compliance specification.

    Encapsulates lot sizing, fractional share support, T+N settlement / lock
    rules, Pattern Day Trader limits, daily price limits, commissions, taxes,
    and execution slippage so strategies stay completely market-agnostic.
    """

    name: str
    market: str
    currency: str
    description: str = ""

    allow_fractional: bool = False
    fractional_precision: int = 6
    buy_lot_size: int = 1
    sell_lot_size: int = 1
    allow_odd_lot_full_exit: bool = True
    allow_short: bool = False
    min_order_notional: float = 0.0

    t_plus_share_lock: int = 0
    t_plus_cash_settlement: int = 0
    pdt_equity_threshold: Optional[float] = None
    pdt_max_day_trades_5d: Optional[int] = None

    slippage_bps: float = 5.0

    def get_lot_size(self, asset: AssetId, side: Side) -> int:
        """Return the required trading lot size for *asset* and *side*."""
        return self.buy_lot_size if side == Side.BUY else self.sell_lot_size

    def normalize_qty(
        self,
        side: Side,
        raw_qty: float,
        current_pos_qty: float,
        asset: AssetId,
    ) -> float:
        """Normalize *raw_qty* to a legal tradable share quantity under this profile.

        Args:
            side: Order direction (BUY or SELL).
            raw_qty: Unrounded target order quantity (must be >= 0).
            current_pos_qty: Current total held shares in *asset*.
            asset: Target asset identifier.

        Returns:
            Legal share quantity (>= 0.0). Returns ``0.0`` if below minimum lot.
        """
        if raw_qty <= 0.0:
            return 0.0

        if self.allow_fractional:
            factor = 10 ** self.fractional_precision
            qty = math.floor(raw_qty * factor) / factor
            if side == Side.SELL and current_pos_qty > 0:
                qty = min(qty, current_pos_qty)
            return qty

        lot = max(1, self.get_lot_size(asset, side))

        if side == Side.SELL:
            clamped = min(raw_qty, current_pos_qty) if not self.allow_short else raw_qty
            # Allow selling the entire position (including odd-lot remainders) on full exit.
            if (
                self.allow_odd_lot_full_exit
                and current_pos_qty > 0
                and abs(clamped - current_pos_qty) <= 1e-6
            ):
                return float(math.floor(current_pos_qty)) if current_pos_qty >= 1.0 else 0.0
            return float((int(math.floor(clamped)) // lot) * lot)

        return float((int(math.floor(raw_qty)) // lot) * lot)

    def execution_price(
        self,
        side: Side,
        reference_price: float,
        *,
        slippage_multiplier: float = 1.0,
    ) -> float:
        """Compute adverse slippage-adjusted execution price from *reference_price*."""
        if reference_price <= 0:
            return reference_price
        bps = max(0.0, self.slippage_bps * slippage_multiplier)
        delta = reference_price * (bps / 10000.0)
        return round(reference_price + delta if side == Side.BUY else max(1e-6, reference_price - delta), 6)

    @abstractmethod
    def estimate_costs(
        self,
        side: Side,
        qty: float,
        price: float,
        asset: AssetId,
        *,
        fee_multiplier: float = 1.0,
        slippage_multiplier: float = 1.0,
    ) -> CostBreakdown:
        """Compute commission, tax, regulatory fees, and slippage cost for an execution."""

    def check_price_limit(
        self,
        side: Side,
        bar: Bar,
        asset: AssetId,
    ) -> Tuple[bool, Optional[str], Optional[str]]:
        """Check whether *bar* is locked by exchange daily price limits.

        Returns:
            Tuple ``(is_executable, reason_code, plain_explanation)``.
        """
        if not bar.is_tradable:
            return (
                False,
                "BAR_SUSPENDED",
                f"{asset.canonical} is suspended or has no tradable bar on {bar.trade_date}.",
            )
        return True, None, None

    def settlement_date(self, trade_date: date, trading_days_offset: int) -> date:
        """Compute settlement or unlock date *trading_days_offset* business days after *trade_date*."""
        return add_business_days(trade_date, trading_days_offset)

    def to_descriptor(self) -> ProfileDescriptor:
        """Export a machine-readable descriptor for CLI, MCP, and Agent prompts."""
        return ProfileDescriptor(
            name=self.name,
            market=self.market,
            currency=self.currency,
            description=self.description,
            allow_fractional=self.allow_fractional,
            buy_lot_size=self.buy_lot_size,
            sell_lot_size=self.sell_lot_size,
            allow_short=self.allow_short,
            t_plus_share_lock=self.t_plus_share_lock,
            t_plus_cash_settlement=self.t_plus_cash_settlement,
            pdt_equity_threshold=self.pdt_equity_threshold,
            pdt_max_day_trades_5d=self.pdt_max_day_trades_5d,
            slippage_bps=self.slippage_bps,
        )
