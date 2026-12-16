# yquant/execution/runner.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Unified ExecutionRunner orchestrating Strategy -> OrderPlanner -> HardRiskGate -> Broker."""

from __future__ import annotations

from datetime import date
from typing import Dict, List, Optional

from pydantic import BaseModel, Field

from yquant.core.exceptions import ExecutionError
from yquant.core.models import (
    ApprovalRequest,
    AssetId,
    Fill,
    OrderIntent,
    OrderStatus,
    RiskAction,
    RiskEvaluation,
)
from yquant.data.panel import MarketDataPanel
from yquant.execution.paper_broker import PaperBroker
from yquant.risk.gate import HardRiskGate
from yquant.risk.planner import OrderPlanner
from yquant.risk.rules import RiskConfig
from yquant.strategy.base import Strategy, StrategyContext


class PaperStepSummary(BaseModel):
    """Structured summary emitted after one :class:`ExecutionRunner` cycle."""

    account_id: str
    profile_name: str
    strategy_name: str
    trade_date: date
    intents_emitted: int = 0
    fills: List[Fill] = Field(default_factory=list)
    pending_approvals: List[ApprovalRequest] = Field(default_factory=list)
    rejected_evaluations: List[RiskEvaluation] = Field(default_factory=list)
    equity: float = 0.0
    settled_cash: float = 0.0
    unsettled_cash: float = 0.0
    market_value: float = 0.0
    drawdown_pct: float = 0.0


class ExecutionRunner:
    """Runs one deterministic strategy evaluation & risk-gated execution cycle on a broker."""

    def __init__(
        self,
        broker: PaperBroker,
        *,
        risk_config: Optional[RiskConfig] = None,
        planner: Optional[OrderPlanner] = None,
    ) -> None:
        self.broker = broker
        self.risk_gate = HardRiskGate(config=risk_config or RiskConfig())
        self.planner = planner or OrderPlanner()

    def step(
        self,
        strategy: Strategy,
        panel: MarketDataPanel,
        *,
        as_of: Optional[date] = None,
    ) -> PaperStepSummary:
        """Execute a single daily cycle on *panel* up to *as_of* (defaults to latest bar)."""
        if not panel.dates:
            raise ExecutionError("ExecutionRunner requires a non-empty MarketDataPanel.")

        td = as_of or panel.end_date
        if td not in panel._bars_by_date:
            raise ExecutionError(f"Date {td.isoformat()} not present in MarketDataPanel.")

        # 1. Reconcile persisted state and roll settlement queues to trade_date.
        self.broker.reconcile()
        self.broker.roll_day(td)

        day_bars = panel.bars_on(td)
        close_prices: Dict[AssetId, float] = {a: b.close for a, b in day_bars.items() if b.close > 0}
        for asset, px in close_prices.items():
            pos = self.broker.ledger.state.positions.get(asset.canonical)
            if pos is not None:
                pos.last_price = px

        # 2. Run strategy strictly on PITView(td).
        pit = panel.pit_view(td)
        ctx = StrategyContext(
            pit=pit,
            portfolio=self.broker.ledger.state,
            profile=self.broker.profile,
        )
        strategy.on_start(ctx)
        returned = strategy.on_bar(ctx)
        intents: List[OrderIntent] = list(ctx._drain_intents())
        if returned:
            intents.extend(returned)

        # 3. Plan orders and run every order through non-bypassable HardRiskGate.
        orders = self.planner.plan(
            intents,
            state=self.broker.ledger.state,
            prices=close_prices,
            profile=self.broker.profile,
            trade_date=td,
        )
        recent_orders = self.broker.list_orders(limit=50)

        fills: List[Fill] = []
        pending_approvals: List[ApprovalRequest] = []
        rejected_evals: List[RiskEvaluation] = []

        for order in orders:
            bar = day_bars.get(order.asset)
            eval_bar = bar.model_copy(update={"open": bar.close}) if bar is not None else None
            evaluation = self.risk_gate.evaluate(
                order,
                state=self.broker.ledger.state,
                profile=self.broker.profile,
                bar=eval_bar,
                trade_date=td,
                ledger=self.broker.ledger,
                recent_orders=recent_orders,
                industry_map=panel.industry_map(),
            )
            self.broker.storage.save_risk_evaluation(self.broker.account_id, evaluation)

            if evaluation.final_action == RiskAction.REQUIRE_APPROVAL:
                req = self.broker.queue_for_approval(order, evaluation)
                pending_approvals.append(req)
                recent_orders.insert(0, req.order)
            elif evaluation.allowed and evaluation.approved_qty > 0.0:
                exec_order = order.model_copy(update={"qty": evaluation.approved_qty})
                fill = self.broker.submit_order(exec_order, reference_bar=bar)
                fills.append(fill)
                recent_orders.insert(0, exec_order)
                strategy.on_fill(
                    fill,
                    StrategyContext(
                        pit=pit,
                        portfolio=self.broker.ledger.state,
                        profile=self.broker.profile,
                    ),
                )
            else:
                rejected_order = order.model_copy(
                    update={"account_id": self.broker.account_id, "status": OrderStatus.REJECTED}
                )
                self.broker.storage.save_order(rejected_order)
                rejected_evals.append(evaluation)

        # 4. Persist mark-to-market NAV snapshot.
        snap = self.broker.mark_to_market(close_prices, td)
        state = self.broker.get_state()
        return PaperStepSummary(
            account_id=self.broker.account_id,
            profile_name=self.broker.profile.name,
            strategy_name=strategy.name,
            trade_date=td,
            intents_emitted=len(intents),
            fills=fills,
            pending_approvals=pending_approvals,
            rejected_evaluations=rejected_evals,
            equity=snap.equity,
            settled_cash=round(state.settled_cash, 4),
            unsettled_cash=round(state.unsettled_cash, 4),
            market_value=snap.market_value,
            drawdown_pct=snap.drawdown_pct,
        )
