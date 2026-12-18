# yquant/interfaces/sdk.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""5-verb beginner-friendly Python SDK facade over the 8-layer Yquant kernel."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple, Type, Union

from yquant.core.models import (
    AssetId,
    BacktestConfig,
    BacktestResult,
    DiagnosticReport,
    ExperimentTrial,
    FillPolicy,
    PortfolioState,
    SnapshotManifest,
    Timeframe,
)
from yquant.core.storage import SQLiteStorage
from yquant.data.base import DataFeed
from yquant.data.mock_feed import MockDataFeed
from yquant.data.panel import MarketDataPanel
from yquant.data.snapshots import SnapshotStore
from yquant.data.yquoter_feed import YquoterDataFeed
from yquant.engine.backtest import BacktestEngine
from yquant.engine.pitfalls import PitfallDetector
from yquant.engine.sandbox_worker import run_isolated_backtest, run_isolated_diagnose
from yquant.execution.paper_broker import PaperBroker
from yquant.execution.runner import ExecutionRunner, PaperStepSummary
from yquant.profiles.base import MarketAccountProfile
from yquant.profiles.registry import get_profile
from yquant.risk.rules import RiskConfig
from yquant.strategy.base import Strategy
from yquant.strategy.registry import resolve_strategy
from yquant.strategy.safety import ASTSafetyGate, SafetyReport


def _normalize_symbols(symbols: Union[str, AssetId, Sequence[Union[str, AssetId]]]) -> List[str]:
    if isinstance(symbols, AssetId):
        return [symbols.canonical]
    if isinstance(symbols, str):
        return [s.strip() for s in symbols.split(",") if s.strip()]
    return [s.canonical if isinstance(s, AssetId) else str(s).strip() for s in symbols if str(s).strip()]


def _load_or_build_panel(
    *,
    symbols: Optional[Union[str, AssetId, Sequence[Union[str, AssetId]]]] = None,
    start: Optional[str] = None,
    end: Optional[str] = None,
    profile_name: str = "us_small_cash",
    snapshot_id: Optional[str] = None,
    panel: Optional[MarketDataPanel] = None,
    feed: Optional[DataFeed] = None,
    store: Optional[SnapshotStore] = None,
    include_filings: bool = False,
    include_profile: bool = False,
    include_financials: bool = False,
    use_mock: bool = False,
    mock_regime: str = "trend_cycles",
) -> MarketDataPanel:
    if panel is not None:
        return panel
    if snapshot_id:
        snap_store = store or SnapshotStore()
        return snap_store.load(snapshot_id)

    if not symbols:
        raise ValueError("Provide either 'symbols', 'snapshot_id', or 'panel'.")
    sym_list = _normalize_symbols(symbols)
    prof = get_profile(profile_name)
    resolved_end = end or date.today().isoformat()
    resolved_start = start or (date.today() - timedelta(days=365)).isoformat()
    active_feed = feed or (MockDataFeed(regime=mock_regime) if use_mock else YquoterDataFeed())
    return active_feed.load_panel(
        sym_list,
        start_date=resolved_start,
        end_date=resolved_end,
        timeframe=Timeframe.D1,
        fqt=1,
        include_filings=include_filings,
        include_profile=include_profile,
        include_financials=include_financials,
        default_market=prof.market,
    )


def create_snapshot(
    symbols: Union[str, AssetId, Sequence[Union[str, AssetId]]],
    start: str,
    end: Optional[str] = None,
    *,
    snapshot_id: Optional[str] = None,
    profile: str = "us_small_cash",
    include_filings: bool = True,
    include_profile: bool = True,
    include_financials: bool = True,
    feed: Optional[DataFeed] = None,
    store: Optional[SnapshotStore] = None,
    use_mock: bool = False,
    mock_regime: str = "trend_cycles",
) -> SnapshotManifest:
    """Fetch market data via Yquoter and freeze an immutable SHA-256 snapshot."""
    panel = _load_or_build_panel(
        symbols=symbols,
        start=start,
        end=end,
        profile_name=profile,
        feed=feed,
        include_filings=include_filings,
        include_profile=include_profile,
        include_financials=include_financials,
        use_mock=use_mock,
        mock_regime=mock_regime,
    )
    snap_store = store or SnapshotStore()
    return snap_store.save(panel, snapshot_id=snapshot_id)


def inspect_market_context(
    *,
    symbols: Optional[Union[str, AssetId, Sequence[Union[str, AssetId]]]] = None,
    start: Optional[str] = None,
    end: Optional[str] = None,
    as_of: Optional[Union[str, date]] = None,
    strict_pit: bool = False,
    profile: str = "us_small_cash",
    snapshot_id: Optional[str] = None,
    feed: Optional[DataFeed] = None,
    store: Optional[SnapshotStore] = None,
    use_mock: bool = False,
    mock_regime: str = "trend_cycles",
) -> Dict[str, Any]:
    """Return deterministic regime stats, volatility, drawdowns, profiles, and PIT filings."""
    panel = _load_or_build_panel(
        symbols=symbols,
        start=start,
        end=end,
        profile_name=profile,
        snapshot_id=snapshot_id,
        feed=feed,
        store=store,
        include_filings=True,
        include_profile=True,
        include_financials=True,
        use_mock=use_mock,
        mock_regime=mock_regime,
    )
    resolved_as_of = date.fromisoformat(as_of) if isinstance(as_of, str) else as_of
    prof = get_profile(profile)
    summary = panel.market_summary(as_of=resolved_as_of, strict_pit=strict_pit)
    summary["profile"] = prof.to_descriptor().model_dump(mode="json")
    return summary


def validate_strategy_code(source_code: str, *, dry_instantiate: bool = True) -> SafetyReport:
    """Validate strategy Python code with :class:`ASTSafetyGate`."""
    return ASTSafetyGate().validate(source_code, dry_instantiate=dry_instantiate)


def backtest(
    strategy: Union[str, Strategy, Type[Strategy]],
    symbols: Optional[Union[str, AssetId, Sequence[Union[str, AssetId]]]] = None,
    start: Optional[str] = None,
    end: Optional[str] = None,
    *,
    profile: Union[str, MarketAccountProfile] = "us_small_cash",
    initial_cash: float = 10000.0,
    params: Optional[Dict[str, Any]] = None,
    config: Optional[BacktestConfig] = None,
    snapshot_id: Optional[str] = None,
    panel: Optional[MarketDataPanel] = None,
    feed: Optional[DataFeed] = None,
    store: Optional[SnapshotStore] = None,
    source_code: Optional[str] = None,
    strict_pit: bool = False,
    isolated: bool = True,
    use_mock: bool = False,
    mock_regime: str = "trend_cycles",
) -> BacktestResult:
    """One-line deterministic backtest with automatic Yquoter data & market rules."""
    prof_name = profile.name if isinstance(profile, MarketAccountProfile) else profile
    resolved_panel = _load_or_build_panel(
        symbols=symbols,
        start=start,
        end=end,
        profile_name=prof_name,
        snapshot_id=snapshot_id,
        panel=panel,
        feed=feed,
        store=store,
        use_mock=use_mock,
        mock_regime=mock_regime,
    )
    cfg = config or BacktestConfig(
        profile_name=prof_name,
        initial_cash=initial_cash,
        strict_pit=strict_pit,
    )
    if strict_pit and not cfg.strict_pit:
        cfg = cfg.model_copy(update={"strict_pit": True})
    if source_code is not None and isolated and isinstance(profile, str):
        return run_isolated_backtest(
            source_code,
            resolved_panel,
            config=cfg,
            params=params,
        )
    if source_code is not None:
        cls = ASTSafetyGate().load_strategy_class(source_code)
        strat = cls(**(params or {}))
    else:
        strat = resolve_strategy(strategy, params=params)

    return BacktestEngine().run(strat, resolved_panel, config=cfg, profile=profile)


def diagnose(
    strategy: Union[str, Strategy, Type[Strategy]],
    symbols: Optional[Union[str, AssetId, Sequence[Union[str, AssetId]]]] = None,
    start: Optional[str] = None,
    end: Optional[str] = None,
    *,
    profile: Union[str, MarketAccountProfile] = "us_small_cash",
    initial_cash: float = 10000.0,
    params: Optional[Dict[str, Any]] = None,
    config: Optional[BacktestConfig] = None,
    snapshot_id: Optional[str] = None,
    panel: Optional[MarketDataPanel] = None,
    feed: Optional[DataFeed] = None,
    store: Optional[SnapshotStore] = None,
    source_code: Optional[str] = None,
    strict_pit: bool = False,
    isolated: bool = True,
    trials_count: Optional[int] = None,
    record_trial: bool = False,
    storage: Optional[SQLiteStorage] = None,
    use_mock: bool = False,
    mock_regime: str = "trend_cycles",
) -> Tuple[BacktestResult, DiagnosticReport]:
    """Run a backtest plus the full 7-point quantitative pitfall diagnostic battery."""
    prof_name = profile.name if isinstance(profile, MarketAccountProfile) else profile
    resolved_panel = _load_or_build_panel(
        symbols=symbols,
        start=start,
        end=end,
        profile_name=prof_name,
        snapshot_id=snapshot_id,
        panel=panel,
        feed=feed,
        store=store,
        use_mock=use_mock,
        mock_regime=mock_regime,
    )
    exp_key = (
        f"{resolved_panel.snapshot_id or ','.join(a.canonical for a in resolved_panel.assets)}:"
        f"{resolved_panel.start_date}:{resolved_panel.end_date}:{prof_name}"
    )
    active_storage = storage if storage is not None else (SQLiteStorage() if record_trial else None)
    eff_trials = trials_count
    if eff_trials is None:
        if active_storage is not None:
            eff_trials = active_storage.count_experiment_trials(exp_key) + (1 if record_trial else 0)
            eff_trials = max(1, eff_trials)
        else:
            eff_trials = 1

    cfg = config or BacktestConfig(
        profile_name=prof_name,
        initial_cash=initial_cash,
        strict_pit=strict_pit,
    )
    if strict_pit and not cfg.strict_pit:
        cfg = cfg.model_copy(update={"strict_pit": True})

    if source_code is not None and isolated and isinstance(profile, str):
        result, report = run_isolated_diagnose(
            source_code,
            resolved_panel,
            config=cfg,
            params=params,
            trials_count=eff_trials,
        )
    else:
        if source_code is not None:
            cls = ASTSafetyGate().load_strategy_class(source_code)
            strat = cls(**(params or {}))
        else:
            strat = resolve_strategy(strategy, params=params)
        result, report = PitfallDetector().diagnose(
            strat,
            resolved_panel,
            config=cfg,
            profile=profile,
            trials_count=eff_trials,
        )

    if record_trial and active_storage is not None:
        active_storage.save_backtest_run(result)
        active_storage.record_experiment_trial(
            ExperimentTrial(
                experiment_key=exp_key,
                strategy_name=result.strategy_name,
                params=result.strategy_params,
                sharpe_ratio=result.metrics.sharpe_ratio,
                total_return_pct=result.metrics.total_return_pct,
                max_drawdown_pct=result.metrics.max_drawdown_pct,
                verdict=report.overall_severity.value,
            )
        )

    return result, report


def paper_create(
    account_id: str,
    *,
    profile: Union[str, MarketAccountProfile] = "us_small_cash",
    initial_cash: float = 10000.0,
    overwrite: bool = False,
    storage: Optional[SQLiteStorage] = None,
) -> PortfolioState:
    """Create a persistent local SQLite paper-trading account."""
    broker = PaperBroker.create_account(
        account_id=account_id,
        profile=profile,
        initial_cash=initial_cash,
        storage=storage,
        overwrite=overwrite,
    )
    return broker.get_state()


def paper_status(
    account_id: str,
    *,
    storage: Optional[SQLiteStorage] = None,
) -> Dict[str, Any]:
    """Inspect current NAV, positions, T+1 locks, settled cash, replay cursor, and approvals."""
    broker = PaperBroker(account_id=account_id, storage=storage)
    state = broker.get_state()
    exec_state = broker.get_execution_state()
    return {
        "account_id": account_id,
        "profile_name": state.profile_name,
        "base_currency": state.base_currency,
        "fill_policy": exec_state.fill_policy.value,
        "last_processed_date": (
            exec_state.last_processed_date.isoformat()
            if exec_state.last_processed_date
            else None
        ),
        "pending_intents": [i.model_dump(mode="json") for i in exec_state.pending_intents],
        "equity": round(state.equity, 4),
        "settled_cash": round(state.settled_cash, 4),
        "unsettled_cash": round(state.unsettled_cash, 4),
        "market_value": round(state.market_value, 4),
        "drawdown_pct": round(state.drawdown_pct * 100.0, 4),
        "realized_pnl": round(state.realized_pnl, 4),
        "total_fees_paid": round(state.total_fees_paid, 4),
        "positions": [
            {
                "asset": pos.asset.canonical,
                "qty": pos.qty,
                "sellable_qty": pos.sellable_qty,
                "locked_qty": pos.locked_qty,
                "avg_cost": round(pos.avg_cost, 4),
                "last_price": round(pos.last_price, 4),
                "market_value": round(pos.market_value, 4),
                "unrealized_pnl": round(pos.unrealized_pnl, 4),
            }
            for pos in state.positions.values()
        ],
        "pending_approvals": [r.model_dump(mode="json") for r in broker.pending_approvals()],
        "recent_fills": [f.model_dump(mode="json") for f in broker.list_fills(limit=10)],
    }


def paper_step(
    account_id: str,
    strategy: Union[str, Strategy, Type[Strategy]],
    symbols: Optional[Union[str, AssetId, Sequence[Union[str, AssetId]]]] = None,
    *,
    start: Optional[str] = None,
    end: Optional[str] = None,
    as_of: Optional[Union[str, date]] = None,
    params: Optional[Dict[str, Any]] = None,
    snapshot_id: Optional[str] = None,
    panel: Optional[MarketDataPanel] = None,
    feed: Optional[DataFeed] = None,
    store: Optional[SnapshotStore] = None,
    risk_config: Optional[RiskConfig] = None,
    require_approval: bool = False,
    fill_policy: Union[FillPolicy, str] = FillPolicy.NEXT_OPEN,
    fee_multiplier: float = 1.0,
    slippage_multiplier: float = 1.0,
    storage: Optional[SQLiteStorage] = None,
    use_mock: bool = False,
    mock_regime: str = "trend_cycles",
) -> PaperStepSummary:
    """Run one daily/periodic paper-trading cycle through HardRiskGate."""
    broker = PaperBroker(account_id=account_id, storage=storage, data_feed=feed)
    resolved_panel = _load_or_build_panel(
        symbols=symbols,
        start=start,
        end=end,
        profile_name=broker.profile.name,
        snapshot_id=snapshot_id,
        panel=panel,
        feed=feed,
        store=store,
        use_mock=use_mock,
        mock_regime=mock_regime,
    )
    strat = resolve_strategy(strategy, params=params)
    rc = risk_config or RiskConfig(
        max_position_weight=1.0,
        min_cash_buffer_pct=0.0,
        require_human_approval=require_approval,
    )
    if require_approval and not rc.require_human_approval:
        rc = rc.model_copy(update={"require_human_approval": True})
    resolved_policy = (
        fill_policy if isinstance(fill_policy, FillPolicy) else FillPolicy(str(fill_policy))
    )
    resolved_as_of = date.fromisoformat(as_of) if isinstance(as_of, str) else as_of
    runner = ExecutionRunner(
        broker,
        risk_config=rc,
        fill_policy=resolved_policy,
        fee_multiplier=fee_multiplier,
        slippage_multiplier=slippage_multiplier,
    )
    return runner.step(strat, resolved_panel, as_of=resolved_as_of)


def paper_approve(
    approval_id: str,
    *,
    approve: bool = True,
    decided_by: str = "human",
    note: str = "",
    expected_account_id: Optional[str] = None,
    expected_qty: Optional[float] = None,
    expected_limit_price: Optional[float] = None,
    reprice_if_stale: bool = False,
    operator_channel: str = "sdk",
    feed: Optional[DataFeed] = None,
    storage: Optional[SQLiteStorage] = None,
) -> Dict[str, Any]:
    """Explicitly approve or reject a queued HITL paper order via an operator channel."""
    store = storage or SQLiteStorage()
    req = store.load_approval_request(approval_id)
    if req is None:
        raise ValueError(f"Approval request '{approval_id}' not found.")
    broker = PaperBroker(account_id=req.account_id, storage=store, data_feed=feed)
    if approve:
        updated, fill = broker.approve_request(
            approval_id,
            decided_by=decided_by,
            note=note,
            expected_account_id=expected_account_id,
            expected_qty=expected_qty,
            expected_limit_price=expected_limit_price,
            reprice_if_stale=reprice_if_stale,
            operator_channel=operator_channel,
        )
        return {
            "approval": updated.model_dump(mode="json"),
            "fill": fill.model_dump(mode="json"),
        }
    updated = broker.reject_request(
        approval_id,
        decided_by=decided_by,
        note=note,
        operator_channel=operator_channel,
    )
    return {"approval": updated.model_dump(mode="json"), "fill": None}
