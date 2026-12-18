# yquant/risk/rules.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Composable deterministic RiskRules powering :class:`HardRiskGate`.

Every rule returns a :class:`RiskDecision` containing both a machine-readable
``reason_code`` and beginner-friendly ``plain_explanation`` + ``suggestion``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Dict, List, Optional

from pydantic import BaseModel, Field

from yquant.core.models import (
    Bar,
    Order,
    PortfolioState,
    RiskAction,
    RiskDecision,
    Side,
    utc_now,
)
from yquant.profiles.base import MarketAccountProfile
from yquant.risk.ledger import PortfolioLedger


class RiskConfig(BaseModel):
    """Deterministic risk parameters enforced identically across backtest, paper, and live."""

    max_position_weight: float = Field(default=0.25, gt=0.0, le=1.0)
    max_industry_weight: Optional[float] = Field(default=None, gt=0.0, le=1.0)
    max_gross_exposure: float = Field(default=1.0, gt=0.0, le=2.0)
    min_cash_buffer_pct: float = Field(default=0.02, ge=0.0, lt=1.0)
    max_order_notional: Optional[float] = Field(default=None, gt=0.0)
    max_drawdown_kill_switch_pct: Optional[float] = Field(default=0.20, gt=0.0, lt=1.0)
    daily_loss_limit_pct: Optional[float] = Field(default=0.05, gt=0.0, lt=1.0)
    duplicate_cooldown_seconds: int = Field(default=0, ge=0)
    require_human_approval: bool = False
    approval_notional_threshold: float = Field(default=0.0, ge=0.0)


@dataclass
class RiskContext:
    """Immutable inputs supplied to every :class:`RiskRule` evaluation."""

    order: Order
    proposed_qty: float
    state: PortfolioState
    profile: MarketAccountProfile
    config: RiskConfig
    bar: Optional[Bar] = None
    trade_date: Optional[date] = None
    ledger: Optional[PortfolioLedger] = None
    recent_orders: List[Order] = field(default_factory=list)
    industry_map: Dict[str, str] = field(default_factory=dict)
    now: datetime = field(default_factory=utc_now)
    fee_multiplier: float = 1.0
    slippage_multiplier: float = 1.0

    @property
    def ref_price(self) -> float:
        """Reference execution price for sizing and cost checks."""
        if self.bar is not None and self.bar.open > 0:
            return self.bar.open
        if self.order.reference_price > 0:
            return self.order.reference_price
        pos = self.state.positions.get(self.order.asset.canonical)
        return pos.last_price if pos is not None else 0.0


class RiskRule(ABC):
    """Abstract base class for pluggable deterministic risk rules."""

    name: str

    @abstractmethod
    def check(self, ctx: RiskContext) -> RiskDecision:
        """Evaluate *ctx* and return a :class:`RiskDecision`."""


def _approve(rule_name: str, qty: float) -> RiskDecision:
    return RiskDecision(
        allowed=True,
        action=RiskAction.APPROVE,
        rule_name=rule_name,
        reason_code="OK",
        message="Passed risk check.",
        original_qty=qty,
        approved_qty=qty,
    )


class DrawdownKillSwitchRule(RiskRule):
    """Portfolio circuit breaker halting new buys once peak-to-trough drawdown hits limit.

    Always permits SELL orders so the account can reduce risk even while tripped.
    """

    name = "drawdown_kill_switch"

    def check(self, ctx: RiskContext) -> RiskDecision:
        limit = ctx.config.max_drawdown_kill_switch_pct
        if limit is None or ctx.order.side == Side.SELL:
            return _approve(self.name, ctx.proposed_qty)

        dd = ctx.state.drawdown_pct
        if dd >= limit:
            return RiskDecision(
                allowed=False,
                action=RiskAction.REJECT,
                rule_name=self.name,
                reason_code="DRAWDOWN_KILL_SWITCH",
                message=f"Drawdown {dd * 100:.2f}% >= kill-switch limit {limit * 100:.2f}%.",
                plain_explanation=(
                    f"Account drawdown has reached {dd * 100:.1f}%, tripping the "
                    f"{limit * 100:.1f}% safety circuit breaker. New buys are paused while "
                    "risk-reducing sells remain allowed."
                ),
                suggestion="Review strategy tail risk, reduce position sizing, or add a trend filter.",
                original_qty=ctx.proposed_qty,
                approved_qty=0.0,
            )
        return _approve(self.name, ctx.proposed_qty)


class DailyLossLimitRule(RiskRule):
    """Halts risk-increasing buys if intraday/session loss breaches ``daily_loss_limit_pct``."""

    name = "daily_loss_limit"

    def check(self, ctx: RiskContext) -> RiskDecision:
        limit = ctx.config.daily_loss_limit_pct
        if limit is None or ctx.order.side == Side.SELL:
            return _approve(self.name, ctx.proposed_qty)

        loss = ctx.state.daily_loss_pct
        if loss >= limit:
            return RiskDecision(
                allowed=False,
                action=RiskAction.REJECT,
                rule_name=self.name,
                reason_code="DAILY_LOSS_LIMIT",
                message=f"Daily loss {loss * 100:.2f}% >= limit {limit * 100:.2f}%.",
                plain_explanation=(
                    f"Today's portfolio loss is {loss * 100:.1f}%, exceeding your "
                    f"{limit * 100:.1f}% daily loss limit. New buys are blocked for today."
                ),
                suggestion="Avoid revenge-trading on sharp down days; wait for the next session.",
                original_qty=ctx.proposed_qty,
                approved_qty=0.0,
            )
        return _approve(self.name, ctx.proposed_qty)


class MarketProfileComplianceRule(RiskRule):
    """Enforces market-specific rules: suspension, price limits, T+1 locks, GFV, PDT, and cash."""

    name = "market_profile_compliance"

    def check(self, ctx: RiskContext) -> RiskDecision:
        qty = ctx.proposed_qty
        asset = ctx.order.asset
        profile = ctx.profile
        state = ctx.state
        pos = state.positions.get(asset.canonical)
        current_qty = pos.qty if pos is not None else 0.0

        # 1. Suspension & daily price limits (e.g. CN ±10% / ±20%).
        if ctx.bar is not None:
            ok, reason_code, explanation = profile.check_price_limit(ctx.order.side, ctx.bar, asset)
            if not ok:
                return RiskDecision(
                    allowed=False,
                    action=RiskAction.REJECT,
                    rule_name=self.name,
                    reason_code=reason_code or "PRICE_LIMIT_BLOCK",
                    message=explanation or "Bar is not tradable due to price limit or suspension.",
                    plain_explanation=explanation or "Exchange price limit or suspension prevented execution.",
                    suggestion="Account for suspended or limit-locked bars in your entry/exit logic.",
                    original_qty=qty,
                    approved_qty=0.0,
                )

        if ctx.order.side == Side.SELL:
            # 2. No short selling check.
            if not profile.allow_short and current_qty <= 0.0:
                return RiskDecision(
                    allowed=False,
                    action=RiskAction.REJECT,
                    rule_name=self.name,
                    reason_code="SHORT_NOT_ALLOWED",
                    message=f"Cannot sell {asset.canonical}: no open position and shorting disabled.",
                    plain_explanation=(
                        f"Profile '{profile.name}' does not allow short selling, and you currently "
                        f"hold 0 shares of {asset.canonical}."
                    ),
                    suggestion="Check ctx.position_qty() before placing a sell order.",
                    original_qty=qty,
                    approved_qty=0.0,
                )

            # 3. T+1 share lock check (China A-shares).
            sellable = pos.sellable_qty if pos is not None else 0.0
            if not profile.allow_short and qty > sellable + 1e-8:
                adjusted = profile.normalize_qty(Side.SELL, sellable, current_qty, asset)
                if adjusted <= 0.0:
                    return RiskDecision(
                        allowed=False,
                        action=RiskAction.REJECT,
                        rule_name=self.name,
                        reason_code="CN_T1_LOCK",
                        message=(
                            f"Sell blocked: 0 sellable shares of {asset.canonical} "
                            f"({current_qty:.0f} held, {pos.locked_qty if pos else 0:.0f} T+1 locked)."
                        ),
                        plain_explanation=(
                            f"You bought {asset.canonical} today under '{profile.name}' T+1 rules, "
                            "so those shares cannot be sold until the next trading day."
                        ),
                        suggestion="Hold positions at least 1 trading day before exiting in A-shares.",
                        original_qty=qty,
                        approved_qty=0.0,
                    )
                return RiskDecision(
                    allowed=True,
                    action=RiskAction.ADJUST,
                    rule_name=self.name,
                    reason_code="CN_T1_LOCK_TRIMMED",
                    message=f"Sell trimmed from {qty} to {adjusted} due to T+1 share lock.",
                    plain_explanation=(
                        f"Only {adjusted} of your {current_qty} shares of {asset.canonical} are "
                        "unlocked for sale today under T+1 rules."
                    ),
                    suggestion="Wait until tomorrow to liquidate the remaining shares bought today.",
                    original_qty=qty,
                    approved_qty=adjusted,
                )

            # 4. US Margin PDT rule (< 4 day trades in 5 rolling business days when equity < $25k).
            td = ctx.trade_date or state.current_date
            if (
                td is not None
                and profile.pdt_equity_threshold is not None
                and profile.pdt_max_day_trades_5d is not None
                and state.equity < profile.pdt_equity_threshold
                and ctx.ledger is not None
                and ctx.ledger.was_bought_today(asset, td)
            ):
                used = ctx.ledger.recent_day_trades_count(td, business_days=5)
                if used >= profile.pdt_max_day_trades_5d:
                    return RiskDecision(
                        allowed=False,
                        action=RiskAction.REJECT,
                        rule_name=self.name,
                        reason_code="US_PDT_LIMIT",
                        message=(
                            f"PDT limit reached: {used} day trades in rolling 5 business days "
                            f"with equity ${state.equity:,.2f} < ${profile.pdt_equity_threshold:,.0f}."
                        ),
                        plain_explanation=(
                            "FINRA Pattern Day Trader rules limit margin accounts under $25,000 to "
                            "3 day trades per 5 rolling business days. Selling today would trigger a PDT flag."
                        ),
                        suggestion="Hold overnight (swing trade) or switch to a cash account profile.",
                        original_qty=qty,
                        approved_qty=0.0,
                    )

            return _approve(self.name, qty)

        # Side.BUY checks: settled cash (GFV guard) & buying power.
        price = ctx.ref_price
        if price <= 0.0:
            return RiskDecision(
                allowed=False,
                action=RiskAction.REJECT,
                rule_name=self.name,
                reason_code="INVALID_PRICE",
                message=f"No valid reference price for {asset.canonical}.",
                plain_explanation=f"Could not price {asset.canonical} to verify buying power.",
                suggestion="Ensure market data contains valid positive open/close prices.",
                original_qty=qty,
                approved_qty=0.0,
            )

        exec_price = profile.execution_price(
            Side.BUY, price, slippage_multiplier=ctx.slippage_multiplier
        )
        costs = profile.estimate_costs(
            Side.BUY,
            qty,
            exec_price,
            asset,
            fee_multiplier=ctx.fee_multiplier,
            slippage_multiplier=ctx.slippage_multiplier,
        )
        needed = qty * exec_price + costs.total_fees
        available_cash = state.settled_cash

        if needed <= available_cash + 1e-6:
            return _approve(self.name, qty)

        # Compute maximum affordable qty within settled_cash (leaving room for fees).
        fee_buffer = 1.0 + (costs.total_fees / max(qty * exec_price, 1e-6))
        max_raw_qty = max(0.0, (available_cash - max(0.0, costs.commission)) / (exec_price * fee_buffer))
        if max_raw_qty <= 0.0 and available_cash > 0.0:
            max_raw_qty = max(0.0, available_cash / (exec_price * 1.01))
        affordable = profile.normalize_qty(Side.BUY, max_raw_qty, current_qty, asset)

        # Re-verify exact cost fits strictly within settled_cash.
        while affordable > 0.0:
            adj_cost = profile.estimate_costs(
                Side.BUY,
                affordable,
                exec_price,
                asset,
                fee_multiplier=ctx.fee_multiplier,
                slippage_multiplier=ctx.slippage_multiplier,
            )
            if affordable * exec_price + adj_cost.total_fees <= available_cash + 1e-6:
                break
            if profile.allow_fractional:
                affordable = profile.normalize_qty(Side.BUY, affordable * 0.995, current_qty, asset)
                if affordable * exec_price < profile.min_order_notional:
                    affordable = 0.0
                    break
            else:
                lot = max(1, profile.get_lot_size(asset, Side.BUY))
                affordable = max(0.0, affordable - lot)

        is_gfv = profile.t_plus_cash_settlement > 0 and state.unsettled_cash > 0.0

        if affordable <= 0.0 or affordable * exec_price < profile.min_order_notional:
            if is_gfv:
                return RiskDecision(
                    allowed=False,
                    action=RiskAction.REJECT,
                    rule_name=self.name,
                    reason_code="US_GFV_SETTLED_CASH",
                    message=(
                        f"Buy blocked to prevent Good Faith Violation: need {needed:.2f} settled "
                        f"cash, have {available_cash:.2f} settled ({state.unsettled_cash:.2f} unsettled)."
                    ),
                    plain_explanation=(
                        f"You have {state.unsettled_cash:.2f} {profile.currency} in unsettled proceeds "
                        f"awaiting T+{profile.t_plus_cash_settlement} settlement, and only "
                        f"{available_cash:.2f} settled cash. Buying with unsettled cash risks a "
                        "Good Faith Violation (GFV)."
                    ),
                    suggestion="Reduce trade turnover or wait 1 trading day for sale proceeds to settle.",
                    original_qty=qty,
                    approved_qty=0.0,
                )
            return RiskDecision(
                allowed=False,
                action=RiskAction.REJECT,
                rule_name=self.name,
                reason_code="INSUFFICIENT_CASH",
                message=f"Insufficient cash: need {needed:.2f}, available {available_cash:.2f}.",
                plain_explanation=(
                    f"Buying {qty} shares of {asset.canonical} requires ~{needed:.2f} "
                    f"{profile.currency}, exceeding available cash ({available_cash:.2f})."
                ),
                suggestion="Lower target position weight or increase starting capital (for high-price lots).",
                original_qty=qty,
                approved_qty=0.0,
            )

        return RiskDecision(
            allowed=True,
            action=RiskAction.ADJUST,
            rule_name=self.name,
            reason_code="US_GFV_TRIMMED" if is_gfv else "CASH_TRIMMED",
            message=f"Buy trimmed from {qty} to {affordable} to fit settled cash {available_cash:.2f}.",
            plain_explanation=(
                "Order size was automatically scaled down to fit settled cash and avoid a GFV."
                if is_gfv
                else "Order size was automatically scaled down to fit available cash plus fees."
            ),
            suggestion="Leave a small cash buffer for slippage and fees.",
            original_qty=qty,
            approved_qty=affordable,
        )


class MaxPositionWeightRule(RiskRule):
    """Caps single-asset position weight at ``config.max_position_weight`` of equity."""

    name = "max_position_weight"

    def check(self, ctx: RiskContext) -> RiskDecision:
        if ctx.order.side == Side.SELL:
            return _approve(self.name, ctx.proposed_qty)

        equity = ctx.state.equity
        price = ctx.ref_price
        if equity <= 0 or price <= 0:
            return _approve(self.name, ctx.proposed_qty)

        pos = ctx.state.positions.get(ctx.order.asset.canonical)
        current_qty = pos.qty if pos is not None else 0.0
        current_val = current_qty * price
        max_val = equity * ctx.config.max_position_weight
        projected_val = current_val + ctx.proposed_qty * price

        if projected_val <= max_val + 1e-6:
            return _approve(self.name, ctx.proposed_qty)

        room_val = max(0.0, max_val - current_val)
        adjusted = ctx.profile.normalize_qty(Side.BUY, room_val / price, current_qty, ctx.order.asset)
        if adjusted <= 0.0 or adjusted * price < ctx.profile.min_order_notional:
            return RiskDecision(
                allowed=False,
                action=RiskAction.REJECT,
                rule_name=self.name,
                reason_code="MAX_POSITION_WEIGHT",
                message=(
                    f"Order would exceed max single-position weight "
                    f"{ctx.config.max_position_weight * 100:.1f}%."
                ),
                plain_explanation=(
                    f"{ctx.order.asset.canonical} is already at or near your "
                    f"{ctx.config.max_position_weight * 100:.0f}% single-stock concentration cap."
                ),
                suggestion="Diversify across multiple assets or adjust max_position_weight consciously.",
                original_qty=ctx.proposed_qty,
                approved_qty=0.0,
            )

        return RiskDecision(
            allowed=True,
            action=RiskAction.ADJUST,
            rule_name=self.name,
            reason_code="MAX_POSITION_WEIGHT_TRIMMED",
            message=(
                f"Buy trimmed from {ctx.proposed_qty} to {adjusted} to stay within "
                f"{ctx.config.max_position_weight * 100:.1f}% single-position cap."
            ),
            plain_explanation=(
                f"Order was trimmed so {ctx.order.asset.canonical} stays under "
                f"{ctx.config.max_position_weight * 100:.0f}% of total portfolio equity."
            ),
            suggestion="Use ctx.target_weight() aligned with your risk cap.",
            original_qty=ctx.proposed_qty,
            approved_qty=adjusted,
        )


class MaxIndustryWeightRule(RiskRule):
    """Caps combined exposure across stocks sharing the same Yquoter ``industry``."""

    name = "max_industry_weight"

    def check(self, ctx: RiskContext) -> RiskDecision:
        cap = ctx.config.max_industry_weight
        if cap is None or ctx.order.side == Side.SELL:
            return _approve(self.name, ctx.proposed_qty)

        industry = ctx.industry_map.get(ctx.order.asset.canonical)
        if not industry or industry.lower() == "unknown":
            return _approve(self.name, ctx.proposed_qty)

        equity = ctx.state.equity
        price = ctx.ref_price
        if equity <= 0 or price <= 0:
            return _approve(self.name, ctx.proposed_qty)

        # Sum current market value across every held position in the same industry.
        same_industry_val = 0.0
        for canonical_id, pos in ctx.state.positions.items():
            if ctx.industry_map.get(canonical_id) == industry:
                px = price if canonical_id == ctx.order.asset.canonical else pos.last_price
                same_industry_val += pos.qty * px

        max_ind_val = equity * cap
        projected = same_industry_val + ctx.proposed_qty * price
        if projected <= max_ind_val + 1e-6:
            return _approve(self.name, ctx.proposed_qty)

        room = max(0.0, max_ind_val - same_industry_val)
        pos = ctx.state.positions.get(ctx.order.asset.canonical)
        adjusted = ctx.profile.normalize_qty(
            Side.BUY, room / price, pos.qty if pos else 0.0, ctx.order.asset
        )
        if adjusted <= 0.0 or adjusted * price < ctx.profile.min_order_notional:
            return RiskDecision(
                allowed=False,
                action=RiskAction.REJECT,
                rule_name=self.name,
                reason_code="MAX_INDUSTRY_WEIGHT",
                message=(
                    f"Order would exceed {cap * 100:.1f}% industry cap for '{industry}' "
                    f"(current exposure {same_industry_val / equity * 100:.1f}%)."
                ),
                plain_explanation=(
                    f"Your portfolio already holds {same_industry_val / equity * 100:.1f}% in the "
                    f"'{industry}' industry (sourced from Yquoter profile), hitting your "
                    f"{cap * 100:.0f}% sector concentration limit."
                ),
                suggestion="Diversify across uncorrelated industries or increase max_industry_weight.",
                original_qty=ctx.proposed_qty,
                approved_qty=0.0,
                metadata={"industry": industry},
            )

        return RiskDecision(
            allowed=True,
            action=RiskAction.ADJUST,
            rule_name=self.name,
            reason_code="MAX_INDUSTRY_WEIGHT_TRIMMED",
            message=(
                f"Buy trimmed from {ctx.proposed_qty} to {adjusted} to keep '{industry}' "
                f"exposure within {cap * 100:.1f}%."
            ),
            plain_explanation=(
                f"Order size was scaled down so total exposure in '{industry}' stays within "
                f"your {cap * 100:.0f}% sector concentration limit."
            ),
            suggestion="Check ctx.industry(asset) when sizing correlated peer stocks.",
            original_qty=ctx.proposed_qty,
            approved_qty=adjusted,
            metadata={"industry": industry},
        )


class MaxGrossExposureRule(RiskRule):
    """Caps total portfolio gross market exposure at ``config.max_gross_exposure``."""

    name = "max_gross_exposure"

    def check(self, ctx: RiskContext) -> RiskDecision:
        if ctx.order.side == Side.SELL:
            return _approve(self.name, ctx.proposed_qty)

        equity = ctx.state.equity
        price = ctx.ref_price
        if equity <= 0 or price <= 0:
            return _approve(self.name, ctx.proposed_qty)

        max_gross = equity * ctx.config.max_gross_exposure
        projected = ctx.state.market_value + ctx.proposed_qty * price
        if projected <= max_gross + 1e-6:
            return _approve(self.name, ctx.proposed_qty)

        room = max(0.0, max_gross - ctx.state.market_value)
        pos = ctx.state.positions.get(ctx.order.asset.canonical)
        adjusted = ctx.profile.normalize_qty(
            Side.BUY, room / price, pos.qty if pos else 0.0, ctx.order.asset
        )
        if adjusted <= 0.0:
            return RiskDecision(
                allowed=False,
                action=RiskAction.REJECT,
                rule_name=self.name,
                reason_code="MAX_GROSS_EXPOSURE",
                message=f"Gross exposure limit ({ctx.config.max_gross_exposure * 100:.0f}%) reached.",
                plain_explanation="Total invested market value is already at the portfolio exposure limit.",
                suggestion="Sell or trim an existing holding before adding a new position.",
                original_qty=ctx.proposed_qty,
                approved_qty=0.0,
            )

        return RiskDecision(
            allowed=True,
            action=RiskAction.ADJUST,
            rule_name=self.name,
            reason_code="MAX_GROSS_EXPOSURE_TRIMMED",
            message=f"Buy trimmed from {ctx.proposed_qty} to {adjusted} to respect gross exposure cap.",
            plain_explanation="Buy order was scaled down to keep total portfolio exposure within limits.",
            suggestion="Ensure target weights across your universe sum to <= max_gross_exposure.",
            original_qty=ctx.proposed_qty,
            approved_qty=adjusted,
        )


class MinCashBufferRule(RiskRule):
    """Preserves at least ``config.min_cash_buffer_pct`` of portfolio equity in cash."""

    name = "min_cash_buffer"

    def check(self, ctx: RiskContext) -> RiskDecision:
        if ctx.order.side == Side.SELL or ctx.config.min_cash_buffer_pct <= 0:
            return _approve(self.name, ctx.proposed_qty)

        equity = ctx.state.equity
        price = ctx.ref_price
        if equity <= 0 or price <= 0:
            return _approve(self.name, ctx.proposed_qty)

        min_cash = equity * ctx.config.min_cash_buffer_pct
        spendable = max(0.0, ctx.state.total_cash - min_cash)
        needed = ctx.proposed_qty * price
        if needed <= spendable + 1e-6:
            return _approve(self.name, ctx.proposed_qty)

        pos = ctx.state.positions.get(ctx.order.asset.canonical)
        adjusted = ctx.profile.normalize_qty(
            Side.BUY, spendable / price, pos.qty if pos else 0.0, ctx.order.asset
        )
        if adjusted <= 0.0:
            return RiskDecision(
                allowed=False,
                action=RiskAction.REJECT,
                rule_name=self.name,
                reason_code="MIN_CASH_BUFFER",
                message=f"Buy would breach {ctx.config.min_cash_buffer_pct * 100:.1f}% cash reserve.",
                plain_explanation=(
                    f"You configured a minimum cash reserve of "
                    f"{ctx.config.min_cash_buffer_pct * 100:.1f}% ({min_cash:.2f} {ctx.profile.currency})."
                ),
                suggestion="Keep total target weights below (1 - min_cash_buffer_pct).",
                original_qty=ctx.proposed_qty,
                approved_qty=0.0,
            )

        return RiskDecision(
            allowed=True,
            action=RiskAction.ADJUST,
            rule_name=self.name,
            reason_code="MIN_CASH_BUFFER_TRIMMED",
            message=f"Buy trimmed from {ctx.proposed_qty} to {adjusted} to preserve cash buffer.",
            plain_explanation="Order was scaled down slightly to preserve your safety cash reserve.",
            suggestion="",
            original_qty=ctx.proposed_qty,
            approved_qty=adjusted,
        )


class MaxOrderNotionalRule(RiskRule):
    """Fat-finger guard capping notional size of any single order."""

    name = "max_order_notional"

    def check(self, ctx: RiskContext) -> RiskDecision:
        cap = ctx.config.max_order_notional
        price = ctx.ref_price
        if cap is None or price <= 0:
            return _approve(self.name, ctx.proposed_qty)

        notional = ctx.proposed_qty * price
        if notional <= cap + 1e-6:
            return _approve(self.name, ctx.proposed_qty)

        return RiskDecision(
            allowed=False,
            action=RiskAction.REJECT,
            rule_name=self.name,
            reason_code="MAX_ORDER_NOTIONAL",
            message=f"Order notional {notional:.2f} exceeds single-order cap {cap:.2f}.",
            plain_explanation=(
                f"Fat-finger safety guard rejected this {notional:.2f} {ctx.profile.currency} "
                f"order because it exceeds your {cap:.2f} single-order maximum."
            ),
            suggestion="Split large trades or explicitly raise max_order_notional in RiskConfig.",
            original_qty=ctx.proposed_qty,
            approved_qty=0.0,
        )


class DuplicateOrderGuardRule(RiskRule):
    """Prevents accidental duplicate submissions for the same asset/side within cooldown."""

    name = "duplicate_order_guard"

    def check(self, ctx: RiskContext) -> RiskDecision:
        cooldown = ctx.config.duplicate_cooldown_seconds
        if cooldown <= 0 or not ctx.recent_orders:
            return _approve(self.name, ctx.proposed_qty)

        for prev in ctx.recent_orders:
            # Orders from different trading sessions are distinct bars, not duplicate clicks.
            if (
                prev.trade_date is not None
                and ctx.trade_date is not None
                and prev.trade_date != ctx.trade_date
            ):
                continue
            if prev.asset == ctx.order.asset and prev.side == ctx.order.side:
                elapsed = abs((ctx.now - prev.created_at).total_seconds())
                if elapsed < cooldown:
                    return RiskDecision(
                        allowed=False,
                        action=RiskAction.REJECT,
                        rule_name=self.name,
                        reason_code="DUPLICATE_ORDER_COOLDOWN",
                        message=(
                            f"Duplicate {ctx.order.side.value} on {ctx.order.asset.canonical} "
                            f"within {cooldown}s cooldown ({elapsed:.0f}s elapsed)."
                        ),
                        plain_explanation=(
                            f"An identical {ctx.order.side.value} order for {ctx.order.asset.canonical} "
                            f"was already placed {elapsed:.0f}s ago; duplicate guard prevented double-ordering."
                        ),
                        suggestion="Wait for the cooldown window or inspect existing orders before retrying.",
                        original_qty=ctx.proposed_qty,
                        approved_qty=0.0,
                    )
        return _approve(self.name, ctx.proposed_qty)
