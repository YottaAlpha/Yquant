# yquant/risk/ledger.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Unified deterministic PortfolioLedger shared identically by Backtest and Paper/Live."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Dict, List, Optional, Set

from yquant.core.models import (
    AssetId,
    CorporateAction,
    CorporateActionType,
    DayTradeRecord,
    Fill,
    NAVSnapshot,
    PortfolioState,
    Position,
    SettlementLot,
    ShareLockLot,
    Side,
)
from yquant.profiles.base import MarketAccountProfile


def _rolling_business_window_start(as_of: date, business_days: int) -> date:
    """Compute the earliest date inside a rolling *business_days* Mon–Fri window ending *as_of*."""
    cur = as_of
    counted = 1 if cur.weekday() < 5 else 0
    while counted < business_days:
        cur -= timedelta(days=1)
        if cur.weekday() < 5:
            counted += 1
    return cur


class PortfolioLedger:
    """Deterministic state machine for cash, positions, T+1 locks/settlement, and PDT counts.

    Both :class:`~yquant.engine.backtest.BacktestEngine` and
    :class:`~yquant.execution.paper_broker.PaperBroker` mutate portfolio state
    solely through this ledger so research and live accounting never drift.
    """

    def __init__(
        self,
        state: PortfolioState,
        profile: MarketAccountProfile,
    ) -> None:
        self.state = state
        self.profile = profile
        # Tracks canonical asset IDs bought on the active trade_date for PDT detection.
        self._bought_today: Set[str] = set()

    @classmethod
    def create(
        cls,
        *,
        account_id: str,
        profile: MarketAccountProfile,
        initial_cash: float,
    ) -> "PortfolioLedger":
        """Create a fresh ledger funded with *initial_cash* settled cash."""
        state = PortfolioState(
            account_id=account_id,
            profile_name=profile.name,
            base_currency=profile.currency,
            initial_cash=float(initial_cash),
            settled_cash=float(initial_cash),
            peak_equity=float(initial_cash),
            day_start_equity=float(initial_cash),
        )
        return cls(state=state, profile=profile)

    def roll_trading_day(self, trade_date: date) -> None:
        """Advance settlement queues and reset daily counters when *trade_date* begins.

        - Moves matured ``SettlementLot`` cash proceeds into ``settled_cash``.
        - Releases matured ``ShareLockLot`` T+1 locks and refreshes ``position.locked_qty``.
        - Resets ``day_start_equity`` and same-day buy tracking on a new trading date.
        """
        is_new_day = self.state.current_date != trade_date
        if is_new_day:
            self._bought_today.clear()

        # 1. Release matured T+N cash settlement lots.
        remaining_cash_lots: List[SettlementLot] = []
        for lot in self.state.unsettled_lots:
            if lot.settle_date <= trade_date:
                self.state.settled_cash = round(self.state.settled_cash + lot.amount, 6)
            else:
                remaining_cash_lots.append(lot)
        self.state.unsettled_lots = remaining_cash_lots

        # 2. Release matured T+N share locks (CN A-share T+1).
        remaining_locks: List[ShareLockLot] = []
        locked_by_asset: Dict[str, float] = {}
        for lock in self.state.share_locks:
            if lock.unlock_date > trade_date:
                remaining_locks.append(lock)
                key = lock.asset.canonical
                locked_by_asset[key] = locked_by_asset.get(key, 0.0) + lock.qty
        self.state.share_locks = remaining_locks

        for key, pos in self.state.positions.items():
            pos.locked_qty = min(pos.qty, locked_by_asset.get(key, 0.0))

        # 3. Prune expired PDT records older than 21 calendar days.
        cutoff = trade_date - timedelta(days=21)
        self.state.day_trades = [dt for dt in self.state.day_trades if dt.trade_date >= cutoff]

        if is_new_day:
            self.state.day_start_equity = self.state.equity
            self.state.current_date = trade_date

    def apply_corporate_action(self, action: CorporateAction) -> bool:
        """Apply a split or cash dividend once on ``ex_date`` prior to open trading.

        Returns ``True`` if an open position was adjusted or credited; returns
        ``False`` when the action was already applied or no shares were held.
        """
        if action.action_id in self.state.applied_corporate_actions:
            return False

        key = action.asset.canonical
        pos = self.state.positions.get(key)
        affected = False

        if pos is not None and pos.qty > 1e-8:
            if action.action_type == CorporateActionType.SPLIT and action.split_ratio:
                ratio = float(action.split_ratio)
                pos.qty = round(pos.qty * ratio, 8)
                pos.avg_cost = round(pos.avg_cost / ratio, 8)
                pos.last_price = round(pos.last_price / ratio, 8)
                locked_total = 0.0
                for lock in self.state.share_locks:
                    if lock.asset == action.asset:
                        lock.qty = round(lock.qty * ratio, 8)
                        locked_total += lock.qty
                pos.locked_qty = min(pos.qty, locked_total)
                affected = True
            elif action.action_type == CorporateActionType.CASH_DIVIDEND and action.cash_amount:
                payout = round(pos.qty * float(action.cash_amount), 6)
                if payout > 0.0:
                    self.state.settled_cash = round(self.state.settled_cash + payout, 6)
                    self.state.realized_pnl = round(self.state.realized_pnl + payout, 6)
                    affected = True

        self.state.applied_corporate_actions.append(action.action_id)
        if self.state.equity > self.state.peak_equity:
            self.state.peak_equity = self.state.equity
        return affected

    def was_bought_today(self, asset: AssetId, trade_date: date) -> bool:
        """Return True if *asset* was purchased on *trade_date* (for PDT day-trade detection)."""
        if self.state.current_date != trade_date:
            return False
        if asset.canonical in self._bought_today:
            return True
        return any(
            lock.asset == asset and lock.trade_date == trade_date
            for lock in self.state.share_locks
        )

    def recent_day_trades_count(self, as_of: date, business_days: int = 5) -> int:
        """Count recorded same-day round-trip trades in the rolling *business_days* window."""
        window_start = _rolling_business_window_start(as_of, business_days)
        return sum(
            1
            for dt in self.state.day_trades
            if window_start <= dt.trade_date <= as_of
        )

    def apply_fill(self, fill: Fill) -> Fill:
        """Apply an executed :class:`Fill` to cash, positions, locks, and PnL.

        Returns:
            A copy of *fill* populated with exact ``realized_pnl`` and ``net_cash_delta``.
        """
        key = fill.asset.canonical
        total_fees = round(fill.commission + fill.tax + fill.regulatory_fee, 6)
        self.state.total_fees_paid = round(self.state.total_fees_paid + total_fees, 6)

        if fill.side == Side.BUY:
            total_cost = round(fill.gross_amount + total_fees, 6)
            self.state.settled_cash = round(self.state.settled_cash - total_cost, 6)
            net_delta = -total_cost
            realized = 0.0

            existing = self.state.positions.get(key)
            if existing is None:
                pos = Position(
                    asset=fill.asset,
                    qty=fill.qty,
                    avg_cost=fill.price,
                    last_price=fill.price,
                    locked_qty=0.0,
                )
                self.state.positions[key] = pos
            else:
                new_qty = existing.qty + fill.qty
                existing.avg_cost = (
                    (existing.qty * existing.avg_cost + fill.qty * fill.price) / new_qty
                    if new_qty > 0
                    else fill.price
                )
                existing.qty = new_qty
                existing.last_price = fill.price
                pos = existing

            self._bought_today.add(key)

            if self.profile.t_plus_share_lock > 0:
                unlock_date = self.profile.settlement_date(
                    fill.trade_date, self.profile.t_plus_share_lock
                )
                self.state.share_locks.append(
                    ShareLockLot(
                        asset=fill.asset,
                        qty=fill.qty,
                        trade_date=fill.trade_date,
                        unlock_date=unlock_date,
                        source_fill_id=fill.fill_id,
                    )
                )
                pos.locked_qty = min(pos.qty, pos.locked_qty + fill.qty)

        else:  # Side.SELL
            net_proceeds = round(fill.gross_amount - total_fees, 6)
            net_delta = net_proceeds

            existing = self.state.positions.get(key)
            avg_cost = existing.avg_cost if existing is not None else fill.price
            realized = round((fill.price - avg_cost) * fill.qty - total_fees, 6)
            self.state.realized_pnl = round(self.state.realized_pnl + realized, 6)

            if existing is not None:
                existing.qty = max(0.0, round(existing.qty - fill.qty, 8))
                existing.last_price = fill.price
                existing.locked_qty = min(existing.qty, existing.locked_qty)
                if existing.qty <= 1e-8:
                    del self.state.positions[key]

            if self.profile.t_plus_cash_settlement > 0 and net_proceeds > 0:
                settle_date = self.profile.settlement_date(
                    fill.trade_date, self.profile.t_plus_cash_settlement
                )
                self.state.unsettled_lots.append(
                    SettlementLot(
                        amount=net_proceeds,
                        trade_date=fill.trade_date,
                        settle_date=settle_date,
                        source_fill_id=fill.fill_id,
                    )
                )
            else:
                self.state.settled_cash = round(self.state.settled_cash + net_proceeds, 6)

            # Record a PDT day trade if the same asset was opened on the same date.
            if self.was_bought_today(fill.asset, fill.trade_date):
                self.state.day_trades.append(
                    DayTradeRecord(
                        asset=fill.asset,
                        trade_date=fill.trade_date,
                        qty=fill.qty,
                    )
                )

        if self.state.equity > self.state.peak_equity:
            self.state.peak_equity = self.state.equity

        return fill.model_copy(
            update={"realized_pnl": realized, "net_cash_delta": net_delta}
        )

    def mark_to_market(
        self,
        prices: Dict[AssetId, float],
        trade_date: date,
        *,
        prev_equity: Optional[float] = None,
    ) -> NAVSnapshot:
        """Update position valuations from *prices* and return a :class:`NAVSnapshot`."""
        for asset, price in prices.items():
            pos = self.state.positions.get(asset.canonical)
            if pos is not None and price > 0:
                pos.last_price = float(price)

        eq = self.state.equity
        if eq > self.state.peak_equity:
            self.state.peak_equity = eq

        daily_ret = 0.0
        if prev_equity is not None and prev_equity > 0:
            daily_ret = (eq / prev_equity - 1.0) * 100.0

        return NAVSnapshot(
            account_id=self.state.account_id,
            trade_date=trade_date,
            equity=round(eq, 4),
            cash=round(self.state.total_cash, 4),
            settled_cash=round(self.state.settled_cash, 4),
            market_value=round(self.state.market_value, 4),
            drawdown_pct=round(self.state.drawdown_pct * 100.0, 4),
            daily_return_pct=round(daily_ret, 4),
        )
