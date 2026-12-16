# yquant/profiles/us.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""US equity market & account profiles: ``us_small_cash`` and ``us_margin_pdt``."""

from __future__ import annotations

from yquant.core.models import AssetId, CostBreakdown, Side
from yquant.profiles.base import MarketAccountProfile


class USSmallCashProfile(MarketAccountProfile):
    """US retail small cash account profile (e.g., < $25k on Alpaca/IBKR/Webull).

    Key rules enforced:
    - Fractional shares allowed (default precision: 6 decimal places; $1 min notional).
    - Zero base equity commission (configurable for tiered brokers).
    - SEC Section 31 & FINRA TAF regulatory fees on sells.
    - **T+1 cash settlement** tracking to prevent Good Faith Violations (GFVs):
      proceeds from selling shares settle on T+1 and cannot fund same-day buys
      beyond settled cash without risking a GFV.
    - No PDT restriction (cash accounts are exempt from Pattern Day Trader rules).
    """

    name = "us_small_cash"
    market = "us"
    currency = "USD"
    description = (
        "US retail cash account with fractional shares, $0 base commission, "
        "SEC/FINRA sell fees, 5 bps slippage, and T+1 settled-cash GFV guard."
    )

    allow_fractional = True
    fractional_precision = 6
    buy_lot_size = 1
    sell_lot_size = 1
    allow_short = False
    min_order_notional = 1.0

    t_plus_share_lock = 0
    t_plus_cash_settlement = 1
    pdt_equity_threshold = None
    pdt_max_day_trades_5d = None

    def __init__(
        self,
        *,
        commission_per_share: float = 0.0,
        min_commission: float = 0.0,
        sec_fee_rate: float = 0.0000278,
        finra_taf_per_share: float = 0.000166,
        finra_taf_cap: float = 8.30,
        slippage_bps: float = 5.0,
        allow_fractional: bool = True,
    ) -> None:
        self.commission_per_share = commission_per_share
        self.min_commission = min_commission
        self.sec_fee_rate = sec_fee_rate
        self.finra_taf_per_share = finra_taf_per_share
        self.finra_taf_cap = finra_taf_cap
        self.slippage_bps = slippage_bps
        self.allow_fractional = allow_fractional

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
        """Compute US equity commission, SEC/FINRA sell fees, and slippage cost."""
        notional = abs(qty * price)
        if notional <= 0.0:
            return CostBreakdown()

        raw_comm = max(self.min_commission, abs(qty) * self.commission_per_share)
        commission = round(raw_comm * fee_multiplier, 6)

        regulatory = 0.0
        if side == Side.SELL:
            sec_fee = notional * self.sec_fee_rate
            taf_fee = min(self.finra_taf_cap, abs(qty) * self.finra_taf_per_share)
            regulatory = round((sec_fee + taf_fee) * fee_multiplier, 6)

        slippage_cost = round(
            notional * max(0.0, self.slippage_bps * slippage_multiplier) / 10000.0,
            6,
        )
        return CostBreakdown(
            commission=commission,
            tax=0.0,
            regulatory_fee=regulatory,
            slippage_cost=slippage_cost,
        )


class USMarginPDTProfile(USSmallCashProfile):
    """US retail margin account profile enforcing the Pattern Day Trader (PDT) rule.

    Key rules enforced:
    - Margin accounts avoid T+1 cash GFV restrictions on buying power
      (``t_plus_cash_settlement = 0`` for buying power),
    - Accounts with equity below $25,000 are capped at **3 day trades per
      rolling 5 business days** (4th day trade is blocked by ``HardRiskGate``).
    """

    name = "us_margin_pdt"
    market = "us"
    currency = "USD"
    description = (
        "US retail margin account enforcing FINRA Pattern Day Trader (PDT) "
        "limit (< 4 day trades per 5 rolling business days when equity < $25,000)."
    )

    allow_fractional = False
    t_plus_share_lock = 0
    t_plus_cash_settlement = 0
    pdt_equity_threshold = 25000.0
    pdt_max_day_trades_5d = 3

    def __init__(
        self,
        *,
        commission_per_share: float = 0.0,
        min_commission: float = 0.0,
        slippage_bps: float = 5.0,
        allow_fractional: bool = False,
    ) -> None:
        super().__init__(
            commission_per_share=commission_per_share,
            min_commission=min_commission,
            slippage_bps=slippage_bps,
            allow_fractional=allow_fractional,
        )
