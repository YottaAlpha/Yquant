# yquant/engine/backtest.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Deterministic event-driven BacktestEngine sharing Layer 3 risk/ledger logic."""

from __future__ import annotations

from datetime import date
from typing import Dict, List, Optional, Tuple, Union

from yquant.core.exceptions import BacktestError
from yquant.core.models import (
    AssetId,
    BacktestConfig,
    BacktestResult,
    Bar,
    Fill,
    FillPolicy,
    NAVSnapshot,
    Order,
    OrderIntent,
    RiskEvaluation,
    SignalJournalEntry,
)
from yquant.data.panel import MarketDataPanel
from yquant.engine.metrics import MetricsCalculator, compute_equal_weight_benchmark
from yquant.profiles.base import MarketAccountProfile
from yquant.profiles.registry import get_profile
from yquant.risk.gate import HardRiskGate
from yquant.risk.ledger import PortfolioLedger
from yquant.risk.planner import OrderPlanner
from yquant.risk.rules import RiskConfig
from yquant.strategy.base import Strategy, StrategyContext


class BacktestEngine:
    """Event-driven daily/swing backtest engine with strict PIT isolation.

    By default (``FillPolicy.NEXT_OPEN``), signals computed from bar ``t`` close
    are executed on bar ``t+1`` open using the exact same :class:`PortfolioLedger`,
    :class:`OrderPlanner`, and :class:`HardRiskGate` used in Paper and Live trading.
    """

    def __init__(self, *, planner: Optional[OrderPlanner] = None) -> None:
        self._planner = planner or OrderPlanner()

    def run(
        self,
        strategy: Strategy,
        panel: MarketDataPanel,
        config: Optional[BacktestConfig] = None,
        *,
        profile: Optional[Union[str, MarketAccountProfile]] = None,
        trials_count: int = 1,
    ) -> BacktestResult:
        """Execute a deterministic backtest and return :class:`BacktestResult`."""
        result, _ = self.run_with_intent_log(
            strategy,
            panel,
            config=config,
            profile=profile,
            trials_count=trials_count,
        )
        return result

    def run_with_intent_log(
        self,
        strategy: Strategy,
        panel: MarketDataPanel,
        config: Optional[BacktestConfig] = None,
        *,
        profile: Optional[Union[str, MarketAccountProfile]] = None,
        trials_count: int = 1,
    ) -> Tuple[BacktestResult, Dict[date, List[OrderIntent]]]:
        """Run backtest and also return per-date emitted :class:`OrderIntent`s for look-ahead checks."""
        if not panel.dates:
            raise BacktestError("Cannot backtest on an empty MarketDataPanel.")

        cfg = config or BacktestConfig()
        resolved_profile = get_profile(profile if profile is not None else cfg.profile_name)
        cfg = cfg.model_copy(update={"profile_name": resolved_profile.name})

        risk_cfg = RiskConfig(
            max_position_weight=cfg.max_position_weight,
            max_industry_weight=cfg.max_industry_weight,
            max_gross_exposure=cfg.max_gross_exposure,
            min_cash_buffer_pct=cfg.min_cash_buffer_pct,
            max_order_notional=cfg.max_order_notional,
            max_drawdown_kill_switch_pct=cfg.max_drawdown_kill_switch_pct,
            daily_loss_limit_pct=cfg.daily_loss_limit_pct,
            duplicate_cooldown_seconds=0,
            require_human_approval=False,
        )
        risk_gate = HardRiskGate(config=risk_cfg)
        ledger = PortfolioLedger.create(
            account_id="backtest",
            profile=resolved_profile,
            initial_cash=cfg.initial_cash,
        )

        # Lifecycle start hook on earliest PIT view.
        first_date = panel.dates[0]
        ledger.roll_trading_day(first_date)
        start_ctx = StrategyContext(
            pit=panel.pit_view(first_date, strict_pit=cfg.strict_pit),
            portfolio=ledger.state,
            profile=resolved_profile,
        )
        strategy.on_start(start_ctx)

        pending_intents: List[OrderIntent] = []
        emitted_intents_by_date: Dict[date, List[OrderIntent]] = {}
        all_fills: List[Fill] = []
        all_risk_evals: List[RiskEvaluation] = []
        equity_curve: List[NAVSnapshot] = []
        signal_journal: List[SignalJournalEntry] = []
        prev_equity: Optional[float] = None

        for td in panel.dates:
            ledger.roll_trading_day(td)
            for ca in panel.corporate_actions_on(td):
                ledger.apply_corporate_action(ca)
            day_bars = panel.bars_on(td)

            # 1. Execute intents queued from previous bar at today's OPEN (NEXT_OPEN policy).
            if cfg.fill_policy == FillPolicy.NEXT_OPEN and pending_intents:
                open_prices = {a: b.open for a, b in day_bars.items() if b.open > 0}
                orders = self._planner.plan(
                    pending_intents,
                    state=ledger.state,
                    prices=open_prices,
                    profile=resolved_profile,
                    trade_date=td,
                )
                self._execute_orders(
                    orders=orders,
                    day_bars=day_bars,
                    use_open=True,
                    td=td,
                    cfg=cfg,
                    profile=resolved_profile,
                    ledger=ledger,
                    risk_gate=risk_gate,
                    strategy=strategy,
                    panel=panel,
                    all_fills=all_fills,
                    all_risk_evals=all_risk_evals,
                )
                pending_intents = []

            # 2. Mark portfolio to today's close so Strategy sees accurate end-of-bar NAV.
            close_prices = {a: b.close for a, b in day_bars.items() if b.close > 0}
            for asset, price in close_prices.items():
                pos = ledger.state.positions.get(asset.canonical)
                if pos is not None:
                    pos.last_price = price

            # 3. Build strict PIT StrategyContext and run strategy.on_bar(ctx).
            pit = panel.pit_view(td, strict_pit=cfg.strict_pit)
            ctx = StrategyContext(
                pit=pit,
                portfolio=ledger.state,
                profile=resolved_profile,
            )
            returned = strategy.on_bar(ctx)
            buffered = ctx._drain_intents()
            bar_intents: List[OrderIntent] = list(buffered)
            if returned:
                bar_intents.extend(returned)

            emitted_intents_by_date[td] = list(bar_intents)
            recorded = ctx._drain_recorded()
            if recorded:
                signal_journal.append(SignalJournalEntry(trade_date=td, values=recorded))

            # 4. Queue intents for next bar open OR fill immediately on SAME_CLOSE.
            if bar_intents:
                if cfg.fill_policy == FillPolicy.SAME_CLOSE:
                    orders = self._planner.plan(
                        bar_intents,
                        state=ledger.state,
                        prices=close_prices,
                        profile=resolved_profile,
                        trade_date=td,
                    )
                    self._execute_orders(
                        orders=orders,
                        day_bars=day_bars,
                        use_open=False,
                        td=td,
                        cfg=cfg,
                        profile=resolved_profile,
                        ledger=ledger,
                        risk_gate=risk_gate,
                        strategy=strategy,
                        panel=panel,
                        all_fills=all_fills,
                        all_risk_evals=all_risk_evals,
                    )
                else:
                    pending_intents = bar_intents

            # 5. Record end-of-day mark-to-market NAV snapshot.
            snap = ledger.mark_to_market(close_prices, td, prev_equity=prev_equity)
            equity_curve.append(snap)
            prev_equity = snap.equity

        # Lifecycle end hook.
        end_ctx = StrategyContext(
            pit=panel.pit_view(panel.dates[-1], strict_pit=cfg.strict_pit),
            portfolio=ledger.state,
            profile=resolved_profile,
        )
        strategy.on_end(end_ctx)

        bench_curve, bench_ret_pct = compute_equal_weight_benchmark(panel, cfg.initial_cash)
        metrics = MetricsCalculator.compute(
            equity_curve=equity_curve,
            fills=all_fills,
            initial_cash=cfg.initial_cash,
            benchmark_return_pct=bench_ret_pct,
            trials_count=trials_count,
        )

        result = BacktestResult(
            strategy_name=strategy.name,
            strategy_params=strategy.get_params(),
            assets=[a.canonical for a in panel.assets],
            start_date=panel.start_date.isoformat(),
            end_date=panel.end_date.isoformat(),
            profile_name=resolved_profile.name,
            price_basis=panel.price_basis,
            fill_policy=cfg.fill_policy,
            data_sources=dict(panel.data_sources),
            snapshot_id=panel.snapshot_id,
            config=cfg,
            metrics=metrics,
            equity_curve=equity_curve,
            benchmark_curve=bench_curve,
            fills=all_fills,
            risk_evaluations=all_risk_evals,
            signal_journal=signal_journal,
        )
        return result, emitted_intents_by_date

    def _execute_orders(
        self,
        *,
        orders: List[Order],
        day_bars: Dict[AssetId, Bar],
        use_open: bool,
        td: date,
        cfg: BacktestConfig,
        profile: MarketAccountProfile,
        ledger: PortfolioLedger,
        risk_gate: HardRiskGate,
        strategy: Strategy,
        panel: MarketDataPanel,
        all_fills: List[Fill],
        all_risk_evals: List[RiskEvaluation],
    ) -> None:
        for order in orders:
            bar = day_bars.get(order.asset)
            if bar is None:
                continue

            raw_px = bar.open if use_open else bar.close
            if raw_px <= 0:
                continue

            eval_order = order.model_copy(update={"reference_price": raw_px, "trade_date": td})
            # For SAME_CLOSE evaluation, align bar.open reference with close price for RiskContext.
            eval_bar = bar if use_open else bar.model_copy(update={"open": bar.close})

            evaluation = risk_gate.evaluate(
                eval_order,
                state=ledger.state,
                profile=profile,
                bar=eval_bar,
                trade_date=td,
                ledger=ledger,
                industry_map=panel.industry_map(),
                now=bar.ts,
                fee_multiplier=cfg.fee_multiplier,
                slippage_multiplier=cfg.slippage_multiplier,
            )
            all_risk_evals.append(evaluation)

            if not evaluation.allowed or evaluation.approved_qty <= 0.0:
                continue

            qty = evaluation.approved_qty
            exec_px = profile.execution_price(
                eval_order.side, raw_px, slippage_multiplier=cfg.slippage_multiplier
            )
            costs = profile.estimate_costs(
                eval_order.side,
                qty,
                exec_px,
                eval_order.asset,
                fee_multiplier=cfg.fee_multiplier,
                slippage_multiplier=cfg.slippage_multiplier,
            )
            gross = round(qty * exec_px, 6)
            settle_dt = profile.settlement_date(td, profile.t_plus_cash_settlement)
            raw_fill = Fill(
                order_id=eval_order.order_id,
                account_id=ledger.state.account_id,
                asset=eval_order.asset,
                side=eval_order.side,
                qty=qty,
                price=exec_px,
                gross_amount=gross,
                commission=costs.commission,
                tax=costs.tax,
                regulatory_fee=costs.regulatory_fee,
                slippage_cost=costs.slippage_cost,
                net_cash_delta=-gross,
                filled_at=bar.ts,
                trade_date=td,
                settle_date=settle_dt,
                reason=eval_order.intent_reason,
            )
            applied = ledger.apply_fill(raw_fill)
            all_fills.append(applied)

            fill_ctx = StrategyContext(
                pit=panel.pit_view(td, strict_pit=cfg.strict_pit),
                portfolio=ledger.state,
                profile=profile,
            )
            strategy.on_fill(applied, fill_ctx)
