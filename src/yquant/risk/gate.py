# yquant/risk/gate.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Non-bypassable deterministic HardRiskGate and Human-in-the-Loop (HITL) policy."""

from __future__ import annotations

from datetime import date, datetime
from typing import Dict, List, Optional, Sequence

from yquant.core.models import (
    Bar,
    Order,
    PortfolioState,
    RiskAction,
    RiskDecision,
    RiskEvaluation,
    utc_now,
)
from yquant.core.registry import PluginRegistry
from yquant.profiles.base import MarketAccountProfile
from yquant.risk.ledger import PortfolioLedger
from yquant.risk.rules import (
    DailyLossLimitRule,
    DrawdownKillSwitchRule,
    DuplicateOrderGuardRule,
    MarketProfileComplianceRule,
    MaxGrossExposureRule,
    MaxIndustryWeightRule,
    MaxOrderNotionalRule,
    MaxPositionWeightRule,
    MinCashBufferRule,
    RiskConfig,
    RiskContext,
    RiskRule,
)

_RISK_RULE_REGISTRY: PluginRegistry[RiskRule] = PluginRegistry(
    group="yquant.risk_rules",
    instantiate=True,
)


def default_risk_rules() -> List[RiskRule]:
    """Return the standard deterministic ordered HardRiskGate rule chain."""
    return [
        DrawdownKillSwitchRule(),
        DailyLossLimitRule(),
        MaxOrderNotionalRule(),
        MaxPositionWeightRule(),
        MaxIndustryWeightRule(),
        MaxGrossExposureRule(),
        MinCashBufferRule(),
        MarketProfileComplianceRule(),
        DuplicateOrderGuardRule(),
    ]


class HardRiskGate:
    """Deterministic, non-bypassable pre-trade risk and compliance gate.

    Every order emitted by a strategy (in Backtest, Paper, or Live mode) must
    pass through :meth:`evaluate` before any broker receives it. When
    ``config.require_human_approval`` is enabled, approved orders above
    ``config.approval_notional_threshold`` are transitioned to
    ``RiskAction.REQUIRE_APPROVAL`` so execution pauses for explicit human sign-off.
    """

    def __init__(
        self,
        config: Optional[RiskConfig] = None,
        rules: Optional[Sequence[RiskRule]] = None,
    ) -> None:
        self.config = config or RiskConfig()
        self.rules: List[RiskRule] = list(rules) if rules is not None else default_risk_rules()

    def evaluate(
        self,
        order: Order,
        *,
        state: PortfolioState,
        profile: MarketAccountProfile,
        bar: Optional[Bar] = None,
        trade_date: Optional[date] = None,
        ledger: Optional[PortfolioLedger] = None,
        recent_orders: Optional[List[Order]] = None,
        industry_map: Optional[Dict[str, str]] = None,
        now: Optional[datetime] = None,
        fee_multiplier: float = 1.0,
        slippage_multiplier: float = 1.0,
    ) -> RiskEvaluation:
        """Evaluate *order* sequentially across every rule in ``self.rules``."""
        original_qty = order.qty
        current_qty = order.qty
        decisions: List[RiskDecision] = []
        was_adjusted = False
        eval_now = now or utc_now()

        for rule in self.rules:
            ctx = RiskContext(
                order=order,
                proposed_qty=current_qty,
                state=state,
                profile=profile,
                config=self.config,
                bar=bar,
                trade_date=trade_date or order.trade_date or state.current_date,
                ledger=ledger,
                recent_orders=recent_orders or [],
                industry_map=industry_map or {},
                now=eval_now,
                fee_multiplier=fee_multiplier,
                slippage_multiplier=slippage_multiplier,
            )
            decision = rule.check(ctx)
            decisions.append(decision)

            if decision.action == RiskAction.REJECT or not decision.allowed:
                return RiskEvaluation(
                    order_id=order.order_id,
                    asset=order.asset,
                    side=order.side,
                    final_action=RiskAction.REJECT,
                    allowed=False,
                    original_qty=original_qty,
                    approved_qty=0.0,
                    decisions=decisions,
                    evaluated_at=eval_now,
                )

            if decision.action == RiskAction.ADJUST:
                was_adjusted = True
                current_qty = decision.approved_qty
                if current_qty <= 0.0:
                    return RiskEvaluation(
                        order_id=order.order_id,
                        asset=order.asset,
                        side=order.side,
                        final_action=RiskAction.REJECT,
                        allowed=False,
                        original_qty=original_qty,
                        approved_qty=0.0,
                        decisions=decisions,
                        evaluated_at=eval_now,
                    )

        # Human-in-the-Loop (HITL) approval gate evaluated after deterministic checks pass.
        ref_price = (
            bar.open
            if (bar is not None and bar.open > 0)
            else order.reference_price
        )
        notional = current_qty * ref_price
        if (
            self.config.require_human_approval
            and notional >= self.config.approval_notional_threshold
        ):
            decisions.append(
                RiskDecision(
                    allowed=False,
                    action=RiskAction.REQUIRE_APPROVAL,
                    rule_name="human_approval_gate",
                    reason_code="HITL_APPROVAL_REQUIRED",
                    message=(
                        f"Order notional {notional:.2f} requires explicit human approval "
                        f"(threshold >= {self.config.approval_notional_threshold:.2f})."
                    ),
                    plain_explanation=(
                        "Human-in-the-loop safety mode is active. Inspect the order details "
                        "and explicitly approve or reject it before execution."
                    ),
                    suggestion="Run 'yquant paper approve <approval_id>' or confirm in the interactive TUI.",
                    original_qty=current_qty,
                    approved_qty=current_qty,
                )
            )
            return RiskEvaluation(
                order_id=order.order_id,
                asset=order.asset,
                side=order.side,
                final_action=RiskAction.REQUIRE_APPROVAL,
                allowed=False,
                original_qty=original_qty,
                approved_qty=current_qty,
                decisions=decisions,
                evaluated_at=eval_now,
            )

        return RiskEvaluation(
            order_id=order.order_id,
            asset=order.asset,
            side=order.side,
            final_action=RiskAction.ADJUST if was_adjusted else RiskAction.APPROVE,
            allowed=True,
            original_qty=original_qty,
            approved_qty=current_qty,
            decisions=decisions,
            evaluated_at=eval_now,
        )
