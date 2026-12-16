# yquant/profiles/hk.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Hong Kong equity market profile (``hk_lot``)."""

from __future__ import annotations

import math
from typing import Dict, Optional

from yquant.core.models import AssetId, CostBreakdown, Side
from yquant.profiles.base import MarketAccountProfile

# Common HKEX board lot sizes; users can extend or override per symbol.
DEFAULT_HK_BOARD_LOTS: Dict[str, int] = {
    "00700": 100,   # Tencent
    "09988": 100,   # Alibaba
    "03690": 100,   # Meituan
    "09618": 50,    # JD.com
    "01810": 200,   # Xiaomi
    "00941": 500,   # China Mobile
    "00005": 400,   # HSBC
    "01299": 200,   # AIA
    "02800": 500,   # Tracker Fund of HK
}


class HKLotProfile(MarketAccountProfile):
    """Hong Kong Stock Exchange (HKEX) board-lot and stamp-duty trading profile.

    Key rules enforced:
    - **Board-lot trading** with per-symbol lot sizes (default 100 shares).
    - **T+0 trading** (``t_plus_share_lock = 0``) with **T+2 cash settlement**
      tracking (``t_plus_cash_settlement = 2``).
    - **Fees**: 0.10% bilateral stamp duty (rounded up to nearest HKD 1),
      HKEX/SFC/AFRC trading levies (~0.0085%), and 0.03% broker commission
      (min HKD 3.0).
    """

    name = "hk_lot"
    market = "hk"
    currency = "HKD"
    description = (
        "Hong Kong HKEX profile: per-symbol board-lot sizing, T+0 trading with "
        "T+2 cash settlement, 0.1% bilateral stamp duty, and exchange levies."
    )

    allow_fractional = False
    buy_lot_size = 100
    sell_lot_size = 100
    allow_odd_lot_full_exit = True
    allow_short = False

    t_plus_share_lock = 0
    t_plus_cash_settlement = 2
    pdt_equity_threshold = None
    pdt_max_day_trades_5d = None

    def __init__(
        self,
        *,
        default_lot_size: int = 100,
        symbol_lot_sizes: Optional[Dict[str, int]] = None,
        commission_rate: float = 0.0003,
        min_commission: float = 3.0,
        stamp_duty_rate: float = 0.001,
        levy_rate: float = 0.000085,
        slippage_bps: float = 10.0,
    ) -> None:
        self.buy_lot_size = default_lot_size
        self.sell_lot_size = default_lot_size
        self.symbol_lot_sizes: Dict[str, int] = dict(DEFAULT_HK_BOARD_LOTS)
        if symbol_lot_sizes:
            self.symbol_lot_sizes.update({k.upper(): int(v) for k, v in symbol_lot_sizes.items()})
        self.commission_rate = commission_rate
        self.min_commission = min_commission
        self.stamp_duty_rate = stamp_duty_rate
        self.levy_rate = levy_rate
        self.slippage_bps = slippage_bps

    def get_lot_size(self, asset: AssetId, side: Side) -> int:
        """Look up HKEX board lot size for *asset*, defaulting to ``buy_lot_size``."""
        return self.symbol_lot_sizes.get(asset.code.upper(), self.buy_lot_size)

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
        """Compute HKEX bilateral stamp duty, levies, broker commission, and slippage."""
        notional = abs(qty * price)
        if notional <= 0.0:
            return CostBreakdown()

        commission = round(
            max(self.min_commission, notional * self.commission_rate) * fee_multiplier,
            6,
        )
        # HKEX statutory stamp duty rounds up to the nearest HKD 1.
        base_stamp = float(math.ceil(notional * self.stamp_duty_rate)) if fee_multiplier > 0 else 0.0
        tax = round(base_stamp * fee_multiplier, 6)
        regulatory = round(notional * self.levy_rate * fee_multiplier, 6)
        slippage_cost = round(
            notional * max(0.0, self.slippage_bps * slippage_multiplier) / 10000.0,
            6,
        )
        return CostBreakdown(
            commission=commission,
            tax=tax,
            regulatory_fee=regulatory,
            slippage_cost=slippage_cost,
        )
