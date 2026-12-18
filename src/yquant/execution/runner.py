# yquant/execution/runner.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Unified ExecutionRunner orchestrating Strategy -> OrderPlanner -> HardRiskGate -> Broker."""

from __future__ import annotations

from datetime import date
from typing import Dict, List, Optional
import weakref

from pydantic import BaseModel, Field

from yquant.core.exceptions import ExecutionError
from yquant.core.models import (
    ApprovalRequest,
    AssetId,
    Bar,
    Fill,
    FillPolicy,
    Order,
    OrderIntent,
    OrderStatus,
    PaperExecutionState,
    RiskAction,
    RiskEvaluation,
)
from yquant.data.panel import MarketDataPanel, PITView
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
    fill_policy: FillPolicy = FillPolicy.NEXT_OPEN
    intents_emitted: int = 0
    pending_intents_queued: int = 0
    pending_intents_executed: int = 0
    skipped_duplicate: bool = False
    fills: List[Fill] = Field(default_factory=list)
    pending_approvals: List[ApprovalRequest] = Field(default_factory=list)
    rejected_evaluations: List[RiskEvaluation] = Field(default_factory=list)
    equity: float = 0.0
    settled_cash: float = 0.0
    unsettled_cash: float = 0.0
    market_value: float = 0.0
    drawdown_pct: float = 0.0


class ExecutionRunner:
    """Runs one deterministic strategy evaluation & risk-gated execution cycle on a broker.

    Mirrors :class:`~yquant.engine.backtest.BacktestEngine` identically:
    by default (``FillPolicy.NEXT_OPEN``), intents emitted on bar ``t`` close
    are persisted in SQLite and executed at bar ``t+1`` open inside a single
    atomic transaction with an idempotent daily replay cursor.
    """

    def __init__(
        self,
        broker: PaperBroker,
        *,
        risk_config: Optional[RiskConfig] = None,
        planner: Optional[OrderPlanner] = None,
        fill_policy: FillPolicy = FillPolicy.NEXT_OPEN,
        fee_multiplier: float = 1.0,
        slippage_multiplier: float = 1.0,
        strict_pit: bool = False,
    ) -> None:
        self.broker = broker
        self.risk_gate = HardRiskGate(config=risk_config or RiskConfig())
        self.planner = planner or OrderPlanner()
        self.fill_policy = fill_policy
        self.fee_multiplier = float(fee_multiplier)
        self.slippage_multiplier = float(slippage_multiplier)
        self.strict_pit = strict_pit
        self._started_strategies: weakref.WeakSet[Strategy] = weakref.WeakSet()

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

        # 1. Reconcile persisted portfolio and replay cursor from SQLite.
        self.broker.reconcile()
        exec_state = self.broker.get_execution_state()

        if exec_state.last_processed_date is not None:
            if td < exec_state.last_processed_date:
                raise ExecutionError(
                    f"Cannot step paper account '{self.broker.account_id}' backward to "
                    f"{td.isoformat()}; replay cursor is already at "
                    f"{exec_state.last_processed_date.isoformat()}."
                )
            if td == exec_state.last_processed_date:
                state = self.broker.get_state()
                return PaperStepSummary(
                    account_id=self.broker.account_id,
                    profile_name=self.broker.profile.name,
                    strategy_name=strategy.name,
                    trade_date=td,
                    fill_policy=exec_state.fill_policy,
                    intents_emitted=0,
                    pending_intents_queued=len(exec_state.pending_intents),
                    pending_intents_executed=0,
                    skipped_duplicate=True,
                    equity=round(state.equity, 4),
                    settled_cash=round(state.settled_cash, 4),
                    unsettled_cash=round(state.unsettled_cash, 4),
                    market_value=round(state.market_value, 4),
                    drawdown_pct=round(state.drawdown_pct * 100.0, 4),
                )

        if self.fill_policy == FillPolicy.SAME_CLOSE and exec_state.pending_intents:
            raise ExecutionError(
                f"Account '{self.broker.account_id}' has {len(exec_state.pending_intents)} "
                "queued NEXT_OPEN intent(s); process them under NEXT_OPEN before switching "
                "to SAME_CLOSE."
            )

        day_bars = panel.bars_on(td)
        pit = panel.pit_view(td, strict_pit=self.strict_pit)
        close_prices: Dict[AssetId, float] = {a: b.close for a, b in day_bars.items() if b.close > 0}

        prev_state = self.broker.ledger.state.model_copy(deep=True)
        prev_bought = set(self.broker.ledger._bought_today)
        started_this_step = False

        fills: List[Fill] = []
        pending_approvals: List[ApprovalRequest] = []
        rejected_evals: List[RiskEvaluation] = []
        pending_executed_count = 0

        try:
            with self.broker.storage.transaction():
                # 2. Roll T+N settlement queues, share locks, and ex-date corporate actions.
                self.broker.roll_day(td)
                cas = panel.corporate_actions_on(td)
                if cas:
                    for ca in cas:
                        self.broker.ledger.apply_corporate_action(ca)
                    self.broker.storage.save_account(self.broker.ledger.state)

                if strategy not in self._started_strategies:
                    strategy.on_start(
                        StrategyContext(
                            pit=pit,
                            portfolio=self.broker.ledger.state,
                            profile=self.broker.profile,
                        )
                    )
                    self._started_strategies.add(strategy)
                    started_this_step = True

                recent_orders = self.broker.list_orders(limit=50)

                # 3. Execute intents queued from the previous bar at today's OPEN (NEXT_OPEN).
                if self.fill_policy == FillPolicy.NEXT_OPEN and exec_state.pending_intents:
                    pending_executed_count = len(exec_state.pending_intents)
                    open_prices: Dict[AssetId, float] = {
                        a: b.open for a, b in day_bars.items() if b.open > 0
                    }
                    open_orders = self.planner.plan(
                        exec_state.pending_intents,
                        state=self.broker.ledger.state,
                        prices=open_prices,
                        profile=self.broker.profile,
                        trade_date=td,
                    )
                    self._execute_orders(
                        orders=open_orders,
                        day_bars=day_bars,
                        use_open=True,
                        td=td,
                        pit=pit,
                        panel=panel,
                        strategy=strategy,
                        recent_orders=recent_orders,
                        fills=fills,
                        pending_approvals=pending_approvals,
                        rejected_evals=rejected_evals,
                    )

                # 4. Mark positions to today's close so Strategy sees accurate end-of-bar NAV.
                for asset, px in close_prices.items():
                    pos = self.broker.ledger.state.positions.get(asset.canonical)
                    if pos is not None:
                        pos.last_price = px

                # 5. Run strategy strictly on PITView(td).
                ctx = StrategyContext(
                    pit=pit,
                    portfolio=self.broker.ledger.state,
                    profile=self.broker.profile,
                )
                returned = strategy.on_bar(ctx)
                intents: List[OrderIntent] = list(ctx._drain_intents())
                if returned:
                    intents.extend(returned)

                # 6. Queue intents for next session OPEN or fill immediately on SAME_CLOSE.
                next_pending_intents: List[OrderIntent] = []
                next_signal_date: Optional[date] = None
                if intents:
                    if self.fill_policy == FillPolicy.SAME_CLOSE:
                        close_orders = self.planner.plan(
                            intents,
                            state=self.broker.ledger.state,
                            prices=close_prices,
                            profile=self.broker.profile,
                            trade_date=td,
                        )
                        self._execute_orders(
                            orders=close_orders,
                            day_bars=day_bars,
                            use_open=False,
                            td=td,
                            pit=pit,
                            panel=panel,
                            strategy=strategy,
                            recent_orders=recent_orders,
                            fills=fills,
                            pending_approvals=pending_approvals,
                            rejected_evals=rejected_evals,
                        )
                    else:
                        next_pending_intents = list(intents)
                        next_signal_date = td

                # 7. Persist EOD mark-to-market NAV snapshot and advance replay cursor atomically.
                snap = self.broker.mark_to_market(close_prices, td)
                self.broker.save_execution_state(
                    PaperExecutionState(
                        account_id=self.broker.account_id,
                        fill_policy=self.fill_policy,
                        last_processed_date=td,
                        pending_intents=next_pending_intents,
                        pending_intents_signal_date=next_signal_date,
                    )
                )
        except Exception:
            self.broker.ledger.state = prev_state
            self.broker.ledger._bought_today = prev_bought
            if started_this_step:
                self._started_strategies.discard(strategy)
            raise

        state = self.broker.get_state()
        return PaperStepSummary(
            account_id=self.broker.account_id,
            profile_name=self.broker.profile.name,
            strategy_name=strategy.name,
            trade_date=td,
            fill_policy=self.fill_policy,
            intents_emitted=len(intents),
            pending_intents_queued=len(next_pending_intents),
            pending_intents_executed=pending_executed_count,
            skipped_duplicate=False,
            fills=fills,
            pending_approvals=pending_approvals,
            rejected_evaluations=rejected_evals,
            equity=snap.equity,
            settled_cash=round(state.settled_cash, 4),
            unsettled_cash=round(state.unsettled_cash, 4),
            market_value=snap.market_value,
            drawdown_pct=snap.drawdown_pct,
        )

    def _execute_orders(
        self,
        *,
        orders: List[Order],
        day_bars: Dict[AssetId, Bar],
        use_open: bool,
        td: date,
        pit: PITView,
        panel: MarketDataPanel,
        strategy: Strategy,
        recent_orders: List[Order],
        fills: List[Fill],
        pending_approvals: List[ApprovalRequest],
        rejected_evals: List[RiskEvaluation],
    ) -> None:
        """Evaluate *orders* through HardRiskGate and execute or queue them."""
        for order in orders:
            bar = day_bars.get(order.asset)
            if bar is None:
                continue

            raw_px = bar.open if use_open else bar.close
            if raw_px <= 0:
                continue

            tags = dict(order.tags)
            tags["fill_policy"] = self.fill_policy.value
            eval_order = order.model_copy(
                update={
                    "reference_price": raw_px,
                    "trade_date": td,
                    "tags": tags,
                }
            )
            eval_bar = bar if use_open else bar.model_copy(update={"open": bar.close})

            evaluation = self.risk_gate.evaluate(
                eval_order,
                state=self.broker.ledger.state,
                profile=self.broker.profile,
                bar=eval_bar,
                trade_date=td,
                ledger=self.broker.ledger,
                recent_orders=recent_orders,
                industry_map=panel.industry_map(),
                fee_multiplier=self.fee_multiplier,
                slippage_multiplier=self.slippage_multiplier,
            )
            self.broker.storage.save_risk_evaluation(self.broker.account_id, evaluation)

            if evaluation.final_action == RiskAction.REQUIRE_APPROVAL:
                req = self.broker.queue_for_approval(eval_order, evaluation)
                pending_approvals.append(req)
                recent_orders.insert(0, req.order)
            elif evaluation.allowed and evaluation.approved_qty > 0.0:
                exec_order = eval_order.model_copy(update={"qty": evaluation.approved_qty})
                fill = self.broker.submit_order(
                    exec_order,
                    reference_bar=bar,
                    use_open=use_open,
                    fee_multiplier=self.fee_multiplier,
                    slippage_multiplier=self.slippage_multiplier,
                )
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
                rejected_order = eval_order.model_copy(
                    update={"account_id": self.broker.account_id, "status": OrderStatus.REJECTED}
                )
                self.broker.storage.save_order(rejected_order)
                rejected_evals.append(evaluation)
