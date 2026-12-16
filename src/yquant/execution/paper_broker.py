# yquant/execution/paper_broker.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Crash-safe local SQLite PaperBroker sharing Layer 3 PortfolioLedger & HardRiskGate."""

from __future__ import annotations

from datetime import date
from typing import Dict, List, Optional, Tuple, Union

from yquant.core.exceptions import ExecutionError
from yquant.core.models import (
    ApprovalRequest,
    ApprovalStatus,
    AssetId,
    Bar,
    Fill,
    NAVSnapshot,
    Order,
    OrderStatus,
    PortfolioState,
    RiskEvaluation,
    utc_now,
)
from yquant.core.storage import SQLiteStorage
from yquant.data.base import DataFeed
from yquant.data.yquoter_feed import YquoterDataFeed
from yquant.execution.broker_base import Broker, register_broker
from yquant.profiles.base import MarketAccountProfile
from yquant.profiles.registry import get_profile
from yquant.risk.gate import HardRiskGate
from yquant.risk.ledger import PortfolioLedger
from yquant.risk.rules import RiskConfig


class PaperBroker(Broker):
    """Persistent local paper-trading broker backed by SQLite WAL ledger.

    Persists positions, settled vs unsettled T+1 cash lots, T+1 share locks,
    PDT counters, orders, fills, risk evaluations, HITL approval tickets, and
    daily NAV snapshots across restarts.
    """

    name = "paper"
    is_live = False

    def __init__(
        self,
        *,
        account_id: str,
        storage: Optional[SQLiteStorage] = None,
        data_feed: Optional[DataFeed] = None,
    ) -> None:
        self.account_id = account_id
        self.storage = storage or SQLiteStorage()
        self.data_feed = data_feed or YquoterDataFeed()

        loaded = self.storage.load_account(account_id)
        if loaded is None:
            raise ExecutionError(
                f"Paper account '{account_id}' does not exist. Create it with PaperBroker.create_account()."
            )
        self.profile: MarketAccountProfile = get_profile(loaded.profile_name)
        self.ledger = PortfolioLedger(state=loaded, profile=self.profile)

    @classmethod
    def create_account(
        cls,
        account_id: str,
        *,
        profile: Union[str, MarketAccountProfile] = "us_small_cash",
        initial_cash: float = 10000.0,
        storage: Optional[SQLiteStorage] = None,
        data_feed: Optional[DataFeed] = None,
        overwrite: bool = False,
    ) -> "PaperBroker":
        """Create and persist a new local paper-trading account."""
        store = storage or SQLiteStorage()
        if not overwrite and store.load_account(account_id) is not None:
            raise ExecutionError(
                f"Paper account '{account_id}' already exists. Pass overwrite=True to reset."
            )
        resolved = get_profile(profile)
        ledger = PortfolioLedger.create(
            account_id=account_id,
            profile=resolved,
            initial_cash=initial_cash,
        )
        store.save_account(ledger.state)
        return cls(account_id=account_id, storage=store, data_feed=data_feed)

    def get_state(self) -> PortfolioState:
        """Return a deep copy of the current persisted :class:`PortfolioState`."""
        return self.ledger.state.model_copy(deep=True)

    def reconcile(self) -> PortfolioState:
        """Reload the latest persisted account state from SQLite."""
        loaded = self.storage.load_account(self.account_id)
        if loaded is None:
            raise ExecutionError(f"Paper account '{self.account_id}' missing from SQLite store.")
        self.profile = get_profile(loaded.profile_name)
        self.ledger = PortfolioLedger(state=loaded, profile=self.profile)
        return self.get_state()

    def roll_day(self, trade_date: date) -> PortfolioState:
        """Roll settlement queues to *trade_date* and persist updated state."""
        self.ledger.roll_trading_day(trade_date)
        self.storage.save_account(self.ledger.state)
        return self.get_state()

    def mark_to_market(
        self,
        prices: Dict[AssetId, float],
        trade_date: date,
    ) -> NAVSnapshot:
        """Mark open positions to *prices* and persist NAV snapshot."""
        snaps = self.storage.list_nav_snapshots(self.account_id)
        prev_eq = snaps[-1].equity if snaps and snaps[-1].trade_date != trade_date else None
        snap = self.ledger.mark_to_market(prices, trade_date, prev_equity=prev_eq)
        self.storage.save_account(self.ledger.state)
        self.storage.save_nav_snapshot(snap)
        return snap

    def submit_order(
        self,
        order: Order,
        *,
        reference_bar: Optional[Bar] = None,
    ) -> Fill:
        """Execute a risk-approved order against *reference_bar* (or live Yquoter quote)."""
        bar = reference_bar
        if bar is None:
            latest = self.data_feed.get_latest_bars([order.asset])
            bar = latest.get(order.asset)

        raw_px = bar.close if (bar is not None and bar.close > 0) else order.reference_price
        if raw_px <= 0:
            raise ExecutionError(f"No valid execution price available for {order.asset.canonical}.")

        td = (
            order.trade_date
            or (bar.trade_date if bar is not None else None)
            or self.ledger.state.current_date
            or date.today()
        )
        self.ledger.roll_trading_day(td)

        exec_px = self.profile.execution_price(order.side, raw_px)
        costs = self.profile.estimate_costs(order.side, order.qty, exec_px, order.asset)
        gross = round(order.qty * exec_px, 6)
        settle_dt = self.profile.settlement_date(td, self.profile.t_plus_cash_settlement)

        filled_order = order.model_copy(
            update={
                "account_id": self.account_id,
                "status": OrderStatus.FILLED,
                "reference_price": raw_px,
                "trade_date": td,
            }
        )
        raw_fill = Fill(
            order_id=filled_order.order_id,
            account_id=self.account_id,
            asset=filled_order.asset,
            side=filled_order.side,
            qty=filled_order.qty,
            price=exec_px,
            gross_amount=gross,
            commission=costs.commission,
            tax=costs.tax,
            regulatory_fee=costs.regulatory_fee,
            slippage_cost=costs.slippage_cost,
            net_cash_delta=-gross,
            filled_at=utc_now(),
            trade_date=td,
            settle_date=settle_dt,
            reason=filled_order.intent_reason,
        )
        applied_fill = self.ledger.apply_fill(raw_fill)

        self.storage.save_order(filled_order)
        self.storage.save_fill(applied_fill)
        self.storage.save_account(self.ledger.state)
        return applied_fill

    def queue_for_approval(
        self,
        order: Order,
        evaluation: RiskEvaluation,
    ) -> ApprovalRequest:
        """Persist a HITL :class:`ApprovalRequest` in ``PENDING`` state without executing it."""
        pending_order = order.model_copy(
            update={
                "account_id": self.account_id,
                "qty": evaluation.approved_qty,
                "status": OrderStatus.PENDING_APPROVAL,
            }
        )
        req = ApprovalRequest(
            account_id=self.account_id,
            order=pending_order,
            risk_evaluation=evaluation,
            status=ApprovalStatus.PENDING,
        )
        self.storage.save_order(pending_order)
        self.storage.save_approval_request(req)
        return req

    def approve_request(
        self,
        approval_id: str,
        *,
        decided_by: str = "human",
        note: str = "",
        reference_bar: Optional[Bar] = None,
        risk_config: Optional[RiskConfig] = None,
    ) -> Tuple[ApprovalRequest, Fill]:
        """Explicitly approve and execute a pending HITL order after re-checking HardRiskGate."""
        req = self.storage.load_approval_request(approval_id)
        if req is None:
            raise ExecutionError(f"Approval request '{approval_id}' not found.")
        if req.account_id != self.account_id:
            raise ExecutionError(
                f"Approval request '{approval_id}' belongs to account '{req.account_id}', "
                f"not '{self.account_id}'."
            )
        if req.status != ApprovalStatus.PENDING:
            raise ExecutionError(
                f"Approval request '{approval_id}' is already '{req.status.value}'."
            )

        self.reconcile()
        # Re-run deterministic HardRiskGate (with HITL disabled post-sign-off) before execution.
        recheck_cfg = (risk_config or RiskConfig()).model_copy(
            update={"require_human_approval": False}
        )
        gate = HardRiskGate(config=recheck_cfg)
        eval_res = gate.evaluate(
            req.order,
            state=self.ledger.state,
            profile=self.profile,
            bar=reference_bar,
            trade_date=req.order.trade_date or date.today(),
            ledger=self.ledger,
        )
        self.storage.save_risk_evaluation(self.account_id, eval_res)
        if not eval_res.allowed or eval_res.approved_qty <= 0.0:
            rejected = req.model_copy(
                update={
                    "status": ApprovalStatus.REJECTED,
                    "decided_at": utc_now(),
                    "decided_by": decided_by,
                    "decision_note": f"Blocked by HardRiskGate re-check: {eval_res.decisions[-1].message}",
                }
            )
            self.storage.save_approval_request(rejected)
            raise ExecutionError(
                f"Approved order '{req.order.order_id}' failed live HardRiskGate re-check."
            )

        exec_order = req.order.model_copy(update={"qty": eval_res.approved_qty})
        fill = self.submit_order(exec_order, reference_bar=reference_bar)
        updated_req = req.model_copy(
            update={
                "status": ApprovalStatus.APPROVED,
                "decided_at": utc_now(),
                "decided_by": decided_by,
                "decision_note": note,
                "order": exec_order.model_copy(update={"status": OrderStatus.FILLED}),
            }
        )
        self.storage.save_approval_request(updated_req)
        return updated_req, fill

    def reject_request(
        self,
        approval_id: str,
        *,
        decided_by: str = "human",
        note: str = "",
    ) -> ApprovalRequest:
        """Reject a pending HITL approval request without submitting any order."""
        req = self.storage.load_approval_request(approval_id)
        if req is None:
            raise ExecutionError(f"Approval request '{approval_id}' not found.")
        if req.status != ApprovalStatus.PENDING:
            raise ExecutionError(
                f"Approval request '{approval_id}' is already '{req.status.value}'."
            )
        rejected_order = req.order.model_copy(update={"status": OrderStatus.REJECTED})
        updated = req.model_copy(
            update={
                "status": ApprovalStatus.REJECTED,
                "decided_at": utc_now(),
                "decided_by": decided_by,
                "decision_note": note,
                "order": rejected_order,
            }
        )
        self.storage.save_order(rejected_order)
        self.storage.save_approval_request(updated)
        return updated

    def list_orders(self, limit: int = 100) -> List[Order]:
        return self.storage.list_orders(self.account_id, limit=limit)

    def list_fills(self, limit: int = 200) -> List[Fill]:
        return self.storage.list_fills(self.account_id, limit=limit)

    def pending_approvals(self) -> List[ApprovalRequest]:
        """Return all pending HITL approval requests for this account."""
        return self.storage.list_approval_requests(self.account_id, ApprovalStatus.PENDING)


register_broker(PaperBroker)
