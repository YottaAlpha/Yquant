# yquant/risk/planner.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Deterministic conversion of high-level :class:`OrderIntent`s into concrete :class:`Order`s."""

from __future__ import annotations

from datetime import date
from typing import Dict, List, Optional, Sequence

from yquant.core.models import (
    AssetId,
    Order,
    OrderIntent,
    PortfolioState,
    Side,
)
from yquant.profiles.base import MarketAccountProfile


class OrderPlanner:
    """Translates declarative strategy intents into lot-normalized concrete orders.

    Emits SELL orders before BUY orders so multi-asset rebalances free capital
    cleanly prior to new purchases.
    """

    def plan(
        self,
        intents: Sequence[OrderIntent],
        *,
        state: PortfolioState,
        prices: Dict[AssetId, float],
        profile: MarketAccountProfile,
        trade_date: Optional[date] = None,
    ) -> List[Order]:
        """Convert *intents* into concrete :class:`Order` objects."""
        if not intents:
            return []

        # Deduplicate per asset (last declarative intent for an asset wins per bar).
        latest_by_asset: Dict[AssetId, OrderIntent] = {}
        for intent in intents:
            latest_by_asset[intent.asset] = intent

        equity = max(0.0, state.equity)
        sell_orders: List[Order] = []
        buy_orders: List[Order] = []

        for asset, intent in latest_by_asset.items():
            ref_price = prices.get(asset, 0.0)
            if ref_price <= 0.0:
                continue

            pos = state.positions.get(asset.canonical)
            current_qty = pos.qty if pos is not None else 0.0

            side: Side
            raw_qty: float
            is_full_exit = False

            if intent.kind == "sell_all":
                if current_qty <= 0.0:
                    continue
                side = Side.SELL
                raw_qty = current_qty
                is_full_exit = True
            elif intent.kind == "buy":
                if intent.value <= 0.0:
                    continue
                side = Side.BUY
                raw_qty = intent.value
            elif intent.kind == "sell":
                if intent.value <= 0.0:
                    continue
                side = Side.SELL
                raw_qty = intent.value
                is_full_exit = current_qty > 0 and raw_qty >= current_qty
            elif intent.kind == "target_weight":
                target_weight = max(0.0, float(intent.value))
                target_notional = equity * target_weight
                target_qty = target_notional / ref_price
                delta = target_qty - current_qty
                if abs(delta) <= 1e-8:
                    continue
                if delta > 0:
                    side = Side.BUY
                    raw_qty = delta
                else:
                    side = Side.SELL
                    raw_qty = abs(delta)
                    is_full_exit = target_weight == 0.0
            elif intent.kind == "target_notional":
                target_notional = max(0.0, float(intent.value))
                target_qty = target_notional / ref_price
                delta = target_qty - current_qty
                if abs(delta) <= 1e-8:
                    continue
                if delta > 0:
                    side = Side.BUY
                    raw_qty = delta
                else:
                    side = Side.SELL
                    raw_qty = abs(delta)
                    is_full_exit = target_notional == 0.0
            else:
                continue

            norm_qty = profile.normalize_qty(side, raw_qty, current_qty, asset)
            if norm_qty <= 0.0:
                continue

            est_notional = norm_qty * ref_price
            if not is_full_exit and est_notional < profile.min_order_notional:
                continue

            order = Order(
                account_id=state.account_id,
                asset=asset,
                side=side,
                qty=norm_qty,
                order_type=intent.order_type,
                limit_price=intent.limit_price,
                reference_price=ref_price,
                trade_date=trade_date,
                intent_reason=intent.reason,
                tags=dict(intent.tags),
            )
            if side == Side.SELL:
                sell_orders.append(order)
            else:
                buy_orders.append(order)

        return sell_orders + buy_orders
