# yquant/execution/paper_broker.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Crash-safe local SQLite PaperBroker sharing Layer 3 PortfolioLedger & HardRiskGate."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Dict, List, Optional, Tuple, Union

from yquant.core.exceptions import ExecutionError
from yquant.core.models import (
    ApprovalRequest,
    ApprovalStatus,
    AssetId,
    Bar,
    Fill,
    FillPolicy,
    NAVSnapshot,
    Order,
    OrderStatus,
    PaperExecutionState,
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
    PDT counters, orders, fills, risk evaluations, HITL approval tickets,
    replay cursor / pending next-open intents, and daily NAV snapshots across
    restarts inside atomic SQLite transactions.
    """

    name = "paper"
    is_live = False

    def __init__(
        self,
        *,
        account_id: str,
        storage: Optional[SQLiteStorage] = None,
        data_feed: Optional[DataFeed] = None,
        profile: Optional[MarketAccountProfile] = None,
    ) -> None:
        self.account_id = account_id
        self.storage = storage or SQLiteStorage()
        self.data_feed = data_feed or YquoterDataFeed()
        self._profile_override = profile

        loaded = self.storage.load_account(account_id)
        if loaded is None:
            raise ExecutionError(
                f"Paper account '{account_id}' does not exist. Create it with PaperBroker.create_account()."
            )
        self.profile: MarketAccountProfile = self._resolve_profile(loaded.profile_name)
        self.ledger = PortfolioLedger(state=loaded, profile=self.profile)

    def _resolve_profile(self, profile_name: str) -> MarketAccountProfile:
        if self._profile_override is not None and self._profile_override.name == profile_name:
            return self._profile_override
        return get_profile(profile_name)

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
        with store.transaction():
            store.reset_account_execution_state(account_id)
            store.save_account(ledger.state)
        profile_override = resolved if isinstance(profile, MarketAccountProfile) else None
        return cls(
            account_id=account_id,
            storage=store,
            data_feed=data_feed,
            profile=profile_override,
        )

    def get_state(self) -> PortfolioState:
        """Return a deep copy of the current persisted :class:`PortfolioState`."""
        return self.ledger.state.model_copy(deep=True)

    def get_execution_state(self) -> PaperExecutionState:
        """Return persisted replay cursor and queued next-open intents for this account."""
        loaded = self.storage.load_paper_execution_state(self.account_id)
        if loaded is not None:
            return loaded
        return PaperExecutionState(account_id=self.account_id)

    def save_execution_state(self, state: PaperExecutionState) -> None:
        """Persist replay cursor and queued next-open intents."""
        self.storage.save_paper_execution_state(state)

    def reconcile(self) -> PortfolioState:
        """Reload the latest persisted account state from SQLite."""
        loaded = self.storage.load_account(self.account_id)
        if loaded is None:
            raise ExecutionError(f"Paper account '{self.account_id}' missing from SQLite store.")
        self.profile = self._resolve_profile(loaded.profile_name)
        self.ledger = PortfolioLedger(state=loaded, profile=self.profile)
        return self.get_state()

    def roll_day(self, trade_date: date) -> PortfolioState:
        """Roll settlement queues to *trade_date* and persist updated state."""
        prev_state = self.ledger.state.model_copy(deep=True)
        prev_bought = set(self.ledger._bought_today)
        try:
            self.ledger.roll_trading_day(trade_date)
            self.storage.save_account(self.ledger.state)
            return self.get_state()
        except Exception:
            self.ledger.state = prev_state
            self.ledger._bought_today = prev_bought
            raise

    def mark_to_market(
        self,
        prices: Dict[AssetId, float],
        trade_date: date,
    ) -> NAVSnapshot:
        """Mark open positions to *prices* and persist NAV snapshot atomically."""
        prev_state = self.ledger.state.model_copy(deep=True)
        try:
            with self.storage.transaction():
                snaps = self.storage.list_nav_snapshots(self.account_id)
                prev_eq = snaps[-1].equity if snaps and snaps[-1].trade_date != trade_date else None
                snap = self.ledger.mark_to_market(prices, trade_date, prev_equity=prev_eq)
                self.storage.save_account(self.ledger.state)
                self.storage.save_nav_snapshot(snap)
            return snap
        except Exception:
            self.ledger.state = prev_state
            raise

    def submit_order(
        self,
        order: Order,
        *,
        reference_bar: Optional[Bar] = None,
        use_open: bool = False,
        fee_multiplier: float = 1.0,
        slippage_multiplier: float = 1.0,
    ) -> Fill:
        """Execute a risk-approved order against *reference_bar* (or live Yquoter quote)."""
        bar = reference_bar
        if bar is None:
            latest = self.data_feed.get_latest_bars([order.asset])
            bar = latest.get(order.asset)

        if bar is not None:
            bar_px = bar.open if use_open else bar.close
            raw_px = bar_px if bar_px > 0 else order.reference_price
        else:
            raw_px = order.reference_price
        if raw_px <= 0:
            raise ExecutionError(f"No valid execution price available for {order.asset.canonical}.")

        td = (
            order.trade_date
            or (bar.trade_date if bar is not None else None)
            or self.ledger.state.current_date
            or date.today()
        )
        prev_state = self.ledger.state.model_copy(deep=True)
        prev_bought = set(self.ledger._bought_today)
        try:
            self.ledger.roll_trading_day(td)

            exec_px = self.profile.execution_price(
                order.side, raw_px, slippage_multiplier=slippage_multiplier
            )
            costs = self.profile.estimate_costs(
                order.side,
                order.qty,
                exec_px,
                order.asset,
                fee_multiplier=fee_multiplier,
                slippage_multiplier=slippage_multiplier,
            )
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

            with self.storage.transaction():
                self.storage.save_order(filled_order)
                self.storage.save_fill(applied_fill)
                self.storage.save_account(self.ledger.state)
            return applied_fill
        except Exception:
            self.ledger.state = prev_state
            self.ledger._bought_today = prev_bought
            raise

    def queue_for_approval(
        self,
        order: Order,
        evaluation: RiskEvaluation,
        *,
        ttl_seconds: int = 900,
    ) -> ApprovalRequest:
        """Persist a HITL :class:`ApprovalRequest` in ``PENDING`` state atomically."""
        created_at = utc_now()
        expires_at = (created_at + timedelta(seconds=ttl_seconds)) if ttl_seconds > 0 else None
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
            created_at=created_at,
            expires_at=expires_at,
            expected_qty=evaluation.approved_qty,
            expected_reference_price=pending_order.limit_price or pending_order.reference_price,
        )
        with self.storage.transaction():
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
        use_open: Optional[bool] = None,
        fee_multiplier: float = 1.0,
        slippage_multiplier: float = 1.0,
        expected_account_id: Optional[str] = None,
        expected_qty: Optional[float] = None,
        expected_limit_price: Optional[float] = None,
        reprice_if_stale: bool = False,
        operator_channel: str = "sdk",
        now: Optional[datetime] = None,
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
        if expected_account_id is not None and req.account_id != expected_account_id:
            raise ExecutionError(
                f"Operator authorization account mismatch: expected '{expected_account_id}', "
                f"ticket belongs to '{req.account_id}'."
            )
        if expected_qty is not None and abs(expected_qty - req.order.qty) > 1e-6:
            raise ExecutionError(
                f"Operator authorization qty mismatch: expected {expected_qty}, "
                f"ticket specifies {req.order.qty}."
            )
        if (
            expected_limit_price is not None
            and req.order.limit_price is not None
            and abs(expected_limit_price - req.order.limit_price) > 1e-6
        ):
            raise ExecutionError(
                f"Operator authorization limit mismatch: expected {expected_limit_price}, "
                f"ticket specifies {req.order.limit_price}."
            )
        if req.status != ApprovalStatus.PENDING:
            raise ExecutionError(
                f"Approval request '{approval_id}' is already '{req.status.value}'."
            )

        eval_now = now or utc_now()
        is_stale = req.expires_at is not None and eval_now > req.expires_at
        if is_stale and not reprice_if_stale:
            cancelled_order = req.order.model_copy(update={"status": OrderStatus.CANCELLED})
            expired_req = req.model_copy(
                update={
                    "status": ApprovalStatus.EXPIRED,
                    "decided_at": eval_now,
                    "decided_by": decided_by,
                    "operator_channel": operator_channel,
                    "decision_note": (
                        "Approval ticket expired before operator confirmation; "
                        "re-price and re-evaluate through HardRiskGate."
                    ),
                    "order": cancelled_order,
                }
            )
            with self.storage.transaction():
                self.storage.save_order(cancelled_order)
                self.storage.save_approval_request(expired_req)
            raise ExecutionError(
                f"Approval request '{approval_id}' expired at {req.expires_at.isoformat()}; "
                "re-price and re-evaluate through HardRiskGate before authorizing."
            )

        self.reconcile()
        use_open_eff = (
            use_open
            if use_open is not None
            else (req.order.tags.get("fill_policy") == FillPolicy.NEXT_OPEN.value)
        )
        candidate_order = req.order
        live_bar = reference_bar
        if is_stale and reprice_if_stale:
            if live_bar is None:
                latest = self.data_feed.get_latest_bars([req.order.asset])
                live_bar = latest.get(req.order.asset)
            if live_bar is None:
                raise ExecutionError(
                    f"Cannot re-price stale approval request '{approval_id}': no fresh bar available."
                )
            fresh_px = live_bar.open if use_open_eff else live_bar.close
            if fresh_px <= 0:
                raise ExecutionError(
                    f"Cannot re-price stale approval request '{approval_id}': invalid bar price."
                )
            candidate_order = req.order.model_copy(
                update={
                    "reference_price": fresh_px,
                    "trade_date": live_bar.trade_date,
                }
            )

        eval_bar = (
            live_bar
            if (live_bar is None or use_open_eff)
            else live_bar.model_copy(update={"open": live_bar.close})
        )

        # Re-run deterministic HardRiskGate (with HITL disabled post-sign-off) before execution.
        recheck_cfg = (risk_config or RiskConfig()).model_copy(
            update={"require_human_approval": False}
        )
        gate = HardRiskGate(config=recheck_cfg)
        eval_res = gate.evaluate(
            candidate_order,
            state=self.ledger.state,
            profile=self.profile,
            bar=eval_bar,
            trade_date=candidate_order.trade_date or date.today(),
            ledger=self.ledger,
            fee_multiplier=fee_multiplier,
            slippage_multiplier=slippage_multiplier,
        )
        if not eval_res.allowed or eval_res.approved_qty <= 0.0:
            rejected = req.model_copy(
                update={
                    "status": ApprovalStatus.REJECTED,
                    "decided_at": eval_now,
                    "decided_by": decided_by,
                    "operator_channel": operator_channel,
                    "decision_note": f"Blocked by HardRiskGate re-check: {eval_res.decisions[-1].message}",
                }
            )
            with self.storage.transaction():
                self.storage.save_risk_evaluation(self.account_id, eval_res)
                self.storage.save_approval_request(rejected)
            raise ExecutionError(
                f"Approved order '{candidate_order.order_id}' failed live HardRiskGate re-check."
            )

        exec_order = candidate_order.model_copy(update={"qty": eval_res.approved_qty})
        prev_state = self.ledger.state.model_copy(deep=True)
        prev_bought = set(self.ledger._bought_today)
        try:
            with self.storage.transaction():
                self.storage.save_risk_evaluation(self.account_id, eval_res)
                fill = self.submit_order(
                    exec_order,
                    reference_bar=live_bar,
                    use_open=use_open_eff,
                    fee_multiplier=fee_multiplier,
                    slippage_multiplier=slippage_multiplier,
                )
                updated_req = req.model_copy(
                    update={
                        "status": ApprovalStatus.APPROVED,
                        "decided_at": eval_now,
                        "decided_by": decided_by,
                        "operator_channel": operator_channel,
                        "decision_note": note,
                        "order": exec_order.model_copy(update={"status": OrderStatus.FILLED}),
                    }
                )
                self.storage.save_approval_request(updated_req)
            return updated_req, fill
        except Exception:
            self.ledger.state = prev_state
            self.ledger._bought_today = prev_bought
            raise

    def reject_request(
        self,
        approval_id: str,
        *,
        decided_by: str = "human",
        note: str = "",
        operator_channel: str = "sdk",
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
                "operator_channel": operator_channel,
                "decision_note": note,
                "order": rejected_order,
            }
        )
        with self.storage.transaction():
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
