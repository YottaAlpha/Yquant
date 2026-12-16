# yquant/profiles/cn.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""China A-share market profile (``cn_ashare_t1``)."""

from __future__ import annotations

from typing import Optional, Tuple

from yquant.core.models import AssetId, Bar, CostBreakdown, Side
from yquant.profiles.base import MarketAccountProfile


class CNAShareT1Profile(MarketAccountProfile):
    """China A-share (SSE/SZSE) trading rules and transaction cost model.

    Key rules enforced:
    - **100-share buy lots** (``buy_lot_size = 100``); odd-lot remainder allowed
      only when selling the entire open position (matching SSE/SZSE rules).
    - **T+1 share lock** (``t_plus_share_lock = 1``): shares purchased on date T
      cannot be sold until T+1. Sale proceeds can fund A-share purchases on T
      (``t_plus_cash_settlement = 0`` for trading buying power).
    - **Daily price limits**: ±10% on main board and ±20% on ChiNext
      (``300``/``301``) and STAR Market (``688``) — blocks buys at limit-up and
      sells at limit-down.
    - **Fees**: 0.025% bilateral commission (min 5 CNY), 0.05% sell-only stamp
      duty (current post-2023 statutory rate), and 0.001% transfer fee.
    """

    name = "cn_ashare_t1"
    market = "cn"
    currency = "CNY"
    description = (
        "China A-share profile: T+1 share lock, 100-share buy lots, ±10%/±20% "
        "price-limit checks, 0.05% sell stamp duty, and 0.025% (min 5 CNY) commission."
    )

    allow_fractional = False
    buy_lot_size = 100
    sell_lot_size = 100
    allow_odd_lot_full_exit = True
    allow_short = False
    min_order_notional = 0.0

    t_plus_share_lock = 1
    t_plus_cash_settlement = 0
    pdt_equity_threshold = None
    pdt_max_day_trades_5d = None

    def __init__(
        self,
        *,
        commission_rate: float = 0.00025,
        min_commission: float = 5.0,
        stamp_duty_rate: float = 0.0005,
        transfer_fee_rate: float = 0.00001,
        slippage_bps: float = 8.0,
    ) -> None:
        self.commission_rate = commission_rate
        self.min_commission = min_commission
        self.stamp_duty_rate = stamp_duty_rate
        self.transfer_fee_rate = transfer_fee_rate
        self.slippage_bps = slippage_bps

    @staticmethod
    def price_limit_pct(asset: AssetId) -> float:
        """Return statutory daily price-limit ratio (0.20 for ChiNext/STAR, 0.10 for main)."""
        code = asset.code.strip()
        if code.startswith(("300", "301", "688", "689")):
            return 0.20
        if code.startswith(("8", "4")):  # BSE 30%
            return 0.30
        return 0.10

    def check_price_limit(
        self,
        side: Side,
        bar: Bar,
        asset: AssetId,
    ) -> Tuple[bool, Optional[str], Optional[str]]:
        """Block buys at daily limit-up and sells at daily limit-down."""
        ok, code, explanation = super().check_price_limit(side, bar, asset)
        if not ok:
            return ok, code, explanation

        if bar.prev_close is None or bar.prev_close <= 0:
            return True, None, None

        limit = self.price_limit_pct(asset)
        # Allow a tiny 0.2% rounding tolerance for adjusted OHLCV tick rounding.
        up_thresh = bar.prev_close * (1.0 + limit - 0.002)
        down_thresh = bar.prev_close * (1.0 - limit + 0.002)

        if side == Side.BUY and bar.open >= up_thresh and bar.low >= up_thresh:
            return (
                False,
                "CN_LIMIT_UP",
                (
                    f"Buy order blocked on {bar.trade_date}: {asset.canonical} opened locked "
                    f"at the +{int(limit * 100)}% daily limit-up (open={bar.open:.2f}, "
                    f"prev_close={bar.prev_close:.2f})."
                ),
            )
        if side == Side.SELL and bar.open <= down_thresh and bar.high <= down_thresh:
            return (
                False,
                "CN_LIMIT_DOWN",
                (
                    f"Sell order blocked on {bar.trade_date}: {asset.canonical} opened locked "
                    f"at the -{int(limit * 100)}% daily limit-down (open={bar.open:.2f}, "
                    f"prev_close={bar.prev_close:.2f})."
                ),
            )
        return True, None, None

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
        """Compute A-share commission (min 5 CNY), sell-only stamp duty, transfer fee, and slippage."""
        notional = abs(qty * price)
        if notional <= 0.0:
            return CostBreakdown()

        commission = round(
            max(self.min_commission, notional * self.commission_rate) * fee_multiplier,
            6,
        )
        tax = round(
            (notional * self.stamp_duty_rate if side == Side.SELL else 0.0) * fee_multiplier,
            6,
        )
        regulatory = round(notional * self.transfer_fee_rate * fee_multiplier, 6)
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
