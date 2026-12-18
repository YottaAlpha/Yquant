# yquant/interfaces/mcp/server.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Persistent Stdio MCP server exposing all 13 deterministic Yquant tools.

Dogfooded by BOTH Yquant's TypeScript Interactive Agent Harness AND external
MCP host agents (Claude Code, OpenAI Codex, Antigravity, Cursor). All logging
is strictly directed to ``sys.stderr`` so ``stdout`` carries clean JSON-RPC.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from typing import Any, Dict, Optional

import yquoter

from yquant.core.config import allow_live_trading, get_db_path, get_snapshot_dir
from yquant.core.exceptions import ExecutionError
from yquant.core.logger import setup_logging
from yquant.core.models import BacktestConfig, ExperimentTrial
from yquant.core.storage import SQLiteStorage
from yquant.data.snapshots import SnapshotStore
from yquant.engine.reporting import render_markdown_report
from yquant.interfaces.sdk import (
    backtest as sdk_backtest,
    create_snapshot as sdk_create_snapshot,
    diagnose as sdk_diagnose,
    inspect_market_context as sdk_inspect_context,
    paper_approve as sdk_paper_approve,
    paper_create as sdk_paper_create,
    paper_status as sdk_paper_status,
    paper_step as sdk_paper_step,
    validate_strategy_code as sdk_validate_code,
)
from yquant.profiles.registry import list_profiles as registry_list_profiles
from yquant.strategy.registry import list_strategies as registry_list_strategies

# Reserve stdout strictly for MCP JSON-RPC stdio framing.
logging.basicConfig(
    stream=sys.stderr,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    level=logging.WARNING,
    force=True,
)
setup_logging(level=logging.WARNING)


def _ok(data: Any, **extra: Any) -> str:
    payload: Dict[str, Any] = {"status": "ok", "data": data}
    payload.update({k: v for k, v in extra.items() if v is not None})
    return json.dumps(payload, default=str, ensure_ascii=False)


def _err(exc: Exception) -> str:
    return json.dumps(
        {"status": "error", "error": f"{type(exc).__name__}: {exc}"},
        ensure_ascii=False,
    )


def _parse_params_json(params_json: Optional[str]) -> Optional[Dict[str, Any]]:
    if not params_json or not params_json.strip():
        return None
    parsed = json.loads(params_json)
    if not isinstance(parsed, dict):
        raise ValueError("params_json must decode to a JSON object.")
    return parsed


# ----------------------------------------------------------------------
# 13 Canonical MCP Tool Handlers (directly awaitable in unit tests)
# ----------------------------------------------------------------------


async def yquant_status() -> str:
    """Report Yquant runtime readiness, Python version, Yquoter sources, and storage paths."""
    try:
        sources = await asyncio.to_thread(yquoter.list_sources_status)
        profiles = [p.name for p in registry_list_profiles()]
        snapshots = [s.snapshot_id for s in SnapshotStore().list_snapshots()[:10]]
        return _ok(
            {
                "yquant_version": "0.1.0",
                "yquoter_version": getattr(yquoter, "__version__", "unknown"),
                "python_version": sys.version.split()[0],
                "db_path": str(get_db_path()),
                "snapshot_dir": str(get_snapshot_dir()),
                "allow_live_trading": allow_live_trading(),
                "profiles": profiles,
                "recent_snapshots": snapshots,
                "yquoter_sources": sources,
            }
        )
    except Exception as exc:
        return _err(exc)


async def list_profiles() -> str:
    """Return full specifications for all registered MarketAccountProfiles."""
    try:
        items = [p.model_dump(mode="json") for p in registry_list_profiles()]
        return _ok(items, count=len(items))
    except Exception as exc:
        return _err(exc)


async def create_snapshot(
    symbols: str,
    start_date: str,
    end_date: Optional[str] = None,
    profile: str = "us_small_cash",
    snapshot_id: Optional[str] = None,
    include_filings: bool = True,
    include_profile: bool = True,
    include_financials: bool = True,
    use_mock: bool = False,
    mock_regime: str = "trend_cycles",
) -> str:
    """Fetch OHLCV, SEC filings, company profile, and PIT financials via Yquoter into a SHA-256 snapshot."""
    try:
        manifest = await asyncio.to_thread(
            sdk_create_snapshot,
            symbols,
            start_date,
            end_date,
            snapshot_id=snapshot_id,
            profile=profile,
            include_filings=include_filings,
            include_profile=include_profile,
            include_financials=include_financials,
            use_mock=use_mock,
            mock_regime=mock_regime,
        )
        return _ok(manifest.model_dump(mode="json"))
    except Exception as exc:
        return _err(exc)


async def inspect_market_context(
    symbols: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    as_of: Optional[str] = None,
    strict_pit: bool = False,
    profile: str = "us_small_cash",
    snapshot_id: Optional[str] = None,
    use_mock: bool = False,
    mock_regime: str = "trend_cycles",
) -> str:
    """Summarize market price regime, volatility, drawdowns, filings, and profile constraints."""
    try:
        summary = await asyncio.to_thread(
            sdk_inspect_context,
            symbols=symbols,
            start=start_date,
            end=end_date,
            as_of=as_of,
            strict_pit=strict_pit,
            profile=profile,
            snapshot_id=snapshot_id,
            use_mock=use_mock,
            mock_regime=mock_regime,
        )
        return _ok(summary)
    except Exception as exc:
        return _err(exc)


async def list_strategies() -> str:
    """List built-in and plugin strategies along with tunable parameter defaults."""
    try:
        items = registry_list_strategies()
        return _ok(items, count=len(items))
    except Exception as exc:
        return _err(exc)


async def validate_strategy_code(source_code: str, dry_instantiate: bool = True) -> str:
    """Validate Python strategy source code via ASTSafetyGate before execution."""
    try:
        report = await asyncio.to_thread(
            sdk_validate_code,
            source_code,
            dry_instantiate=dry_instantiate,
        )
        return _ok(report.model_dump(mode="json"))
    except Exception as exc:
        return _err(exc)


async def run_backtest(
    strategy: str = "sma_cross",
    symbols: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    profile: str = "us_small_cash",
    initial_cash: float = 10000.0,
    params_json: Optional[str] = None,
    snapshot_id: Optional[str] = None,
    source_code: Optional[str] = None,
    max_position_weight: float = 1.0,
    max_industry_weight: Optional[float] = None,
    strict_pit: bool = False,
    use_mock: bool = False,
    mock_regime: str = "trend_cycles",
) -> str:
    """Run a deterministic backtest on a built-in, local file, or AST-verified strategy."""
    try:
        params = _parse_params_json(params_json)
        cfg = BacktestConfig(
            profile_name=profile,
            initial_cash=initial_cash,
            max_position_weight=max_position_weight,
            max_industry_weight=max_industry_weight,
            strict_pit=strict_pit,
        )
        res = await asyncio.to_thread(
            sdk_backtest,
            strategy,
            symbols,
            start_date,
            end_date,
            profile=profile,
            initial_cash=initial_cash,
            params=params,
            config=cfg,
            snapshot_id=snapshot_id,
            source_code=source_code,
            use_mock=use_mock,
            mock_regime=mock_regime,
        )
        # Keep equity curve compact (downsampled if >120 pts) for token efficiency while keeping exact metrics.
        curve = res.equity_curve
        step = max(1, len(curve) // 60)
        compact_curve = [
            {"trade_date": p.trade_date.isoformat(), "equity": p.equity, "drawdown_pct": p.drawdown_pct}
            for p in curve[::step]
        ]
        if curve and compact_curve[-1]["trade_date"] != curve[-1].trade_date.isoformat():
            last = curve[-1]
            compact_curve.append(
                {"trade_date": last.trade_date.isoformat(), "equity": last.equity, "drawdown_pct": last.drawdown_pct}
            )
        return _ok(
            {
                "run_id": res.run_id,
                "strategy_name": res.strategy_name,
                "strategy_params": res.strategy_params,
                "assets": res.assets,
                "start_date": res.start_date,
                "end_date": res.end_date,
                "profile_name": res.profile_name,
                "fill_policy": res.fill_policy.value,
                "price_basis": res.price_basis.value,
                "data_sources": res.data_sources,
                "snapshot_id": res.snapshot_id,
                "metrics": res.metrics.model_dump(mode="json"),
                "equity_curve": compact_curve,
                "recent_fills": [f.model_dump(mode="json") for f in res.fills[-15:]],
            }
        )
    except Exception as exc:
        return _err(exc)


async def diagnose_strategy(
    strategy: str = "sma_cross",
    symbols: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    profile: str = "us_small_cash",
    initial_cash: float = 10000.0,
    params_json: Optional[str] = None,
    snapshot_id: Optional[str] = None,
    source_code: Optional[str] = None,
    strict_pit: bool = False,
    trials_count: Optional[int] = None,
    record_trial: bool = True,
    include_markdown: bool = False,
    use_mock: bool = False,
    mock_regime: str = "trend_cycles",
) -> str:
    """Run deterministic backtest + 7-point PitfallDetector health check."""
    try:
        params = _parse_params_json(params_json)
        result, report = await asyncio.to_thread(
            sdk_diagnose,
            strategy,
            symbols,
            start_date,
            end_date,
            profile=profile,
            initial_cash=initial_cash,
            params=params,
            snapshot_id=snapshot_id,
            source_code=source_code,
            strict_pit=strict_pit,
            trials_count=trials_count,
            record_trial=record_trial,
            use_mock=use_mock,
            mock_regime=mock_regime,
        )
        curve = result.equity_curve
        step = max(1, len(curve) // 48)
        sparkline = [round(p.equity, 2) for p in curve[::step]]
        if curve and sparkline[-1] != round(curve[-1].equity, 2):
            sparkline.append(round(curve[-1].equity, 2))

        payload: Dict[str, Any] = {
            "report": report.model_dump(mode="json"),
            "summary_text": report.summary(),
            "assets": result.assets,
            "start_date": result.start_date,
            "end_date": result.end_date,
            "data_sources": result.data_sources,
            "equity_sparkline": sparkline,
        }
        if include_markdown:
            payload["markdown_report"] = render_markdown_report(result, report)
        return _ok(payload)
    except Exception as exc:
        return _err(exc)


async def record_experiment_trial(
    experiment_key: str,
    strategy_name: str,
    sharpe_ratio: float,
    total_return_pct: float = 0.0,
    max_drawdown_pct: float = 0.0,
    verdict: str = "reviewed",
    notes: str = "",
    params_json: Optional[str] = None,
) -> str:
    """Record a strategy experiment trial in SQLite and return updated trial count."""
    try:
        params = _parse_params_json(params_json) or {}
        store = SQLiteStorage()
        trial = ExperimentTrial(
            experiment_key=experiment_key,
            strategy_name=strategy_name,
            params=params,
            sharpe_ratio=sharpe_ratio,
            total_return_pct=total_return_pct,
            max_drawdown_pct=max_drawdown_pct,
            verdict=verdict,
            notes=notes,
        )
        count = await asyncio.to_thread(store.record_experiment_trial, trial)
        return _ok({"trial_id": trial.trial_id, "experiment_key": experiment_key, "trials_count": count})
    except Exception as exc:
        return _err(exc)


async def paper_create_account(
    account_id: str,
    profile: str = "us_small_cash",
    initial_cash: float = 10000.0,
    overwrite: bool = False,
) -> str:
    """Create a persistent SQLite paper-trading account under a MarketAccountProfile."""
    try:
        state = await asyncio.to_thread(
            sdk_paper_create,
            account_id,
            profile=profile,
            initial_cash=initial_cash,
            overwrite=overwrite,
        )
        return _ok(state.model_dump(mode="json"))
    except Exception as exc:
        return _err(exc)


async def paper_status(account_id: str) -> str:
    """Inspect paper account NAV, settled/unsettled cash, T+1 locks, positions, and pending approvals."""
    try:
        status = await asyncio.to_thread(sdk_paper_status, account_id)
        return _ok(status)
    except Exception as exc:
        return _err(exc)


async def paper_step(
    account_id: str,
    strategy: str,
    symbols: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    as_of: Optional[str] = None,
    params_json: Optional[str] = None,
    snapshot_id: Optional[str] = None,
    require_approval: bool = True,
    fill_policy: str = "next_open",
    use_mock: bool = False,
    mock_regime: str = "trend_cycles",
) -> str:
    """Execute one strategy cycle on a paper account through HardRiskGate (queues HITL approvals)."""
    try:
        params = _parse_params_json(params_json)
        summary = await asyncio.to_thread(
            sdk_paper_step,
            account_id,
            strategy,
            symbols,
            start=start_date,
            end=end_date,
            as_of=as_of,
            params=params,
            snapshot_id=snapshot_id,
            require_approval=require_approval,
            fill_policy=fill_policy,
            use_mock=use_mock,
            mock_regime=mock_regime,
        )
        return _ok(summary.model_dump(mode="json"))
    except Exception as exc:
        return _err(exc)


def _mcp_operator_approve_enabled() -> bool:
    return os.environ.get("YQUANT_MCP_ENABLE_OPERATOR_APPROVE", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }


async def paper_approve(
    approval_id: str,
    approve: bool = True,
    decided_by: str = "human",
    note: str = "",
) -> str:
    """Operator-only HITL decision handler for queued paper orders.

    Disabled on the agent-facing MCP channel by default so external LLM hosts
    cannot self-approve queued orders. Human operators authorize orders via
    the operator CLI (``yquant paper approve <approval_id>``) or Python SDK.
    """
    try:
        if not _mcp_operator_approve_enabled():
            raise ExecutionError(
                "paper_approve is disabled on the agent-facing MCP channel. "
                "Authorize queued paper orders strictly via the operator CLI "
                "(`yquant paper approve <approval_id> --by <operator>`) or Python SDK."
            )
        outcome = await asyncio.to_thread(
            sdk_paper_approve,
            approval_id,
            approve=approve,
            decided_by=decided_by,
            note=note,
            operator_channel="mcp_operator",
        )
        return _ok(outcome)
    except Exception as exc:
        return _err(exc)


def create_mcp_server(*, include_operator_tools: bool = False):
    """Instantiate and register Yquant MCP tools (supports ``mcp >= 2.0`` and ``mcp 1.x``).

    By default registers the 12 agent-safe read/research/proposal tools and
    excludes ``paper_approve`` so agent-facing MCP clients cannot authorize
    orders directly.
    """
    try:
        from mcp.server.mcpserver import MCPServer as _ServerCls
    except ModuleNotFoundError:
        from mcp.server.fastmcp import FastMCP as _ServerCls

    server = _ServerCls(
        "Yquant",
        instructions=(
            "Deterministic cross-market quantitative research, 7-point pitfall auditing, "
            "HardRiskGate compliance, and persistent SQLite paper-trading server built on Yquoter. "
            "Always run validate_strategy_code before executing untrusted strategy code. "
            "Human order approval is isolated to the operator CLI (`yquant paper approve`)."
        ),
    )
    tool_specs = [
        (yquant_status, "Report Yquant version, Yquoter active sources, profiles, and snapshots."),
        (list_profiles, "List all registered MarketAccountProfiles (US/CN/HK rules & costs)."),
        (create_snapshot, "Fetch market data via Yquoter and freeze a SHA-256 dataset snapshot."),
        (inspect_market_context, "Analyze price regime, volatility, drawdown, and PIT SEC filings."),
        (list_strategies, "List built-in and plugin strategies with tunable parameter defaults."),
        (validate_strategy_code, "Validate Python strategy code with ASTSafetyGate."),
        (run_backtest, "Run a deterministic event-driven backtest under a MarketAccountProfile."),
        (diagnose_strategy, "Run backtest + full 7-point PitfallDetector quantitative audit."),
        (record_experiment_trial, "Log a research trial to track multiple-testing (anti-p-hacking)."),
        (paper_create_account, "Create a persistent local SQLite paper-trading account."),
        (paper_status, "Inspect paper account NAV, cash settlement, positions, and pending approvals."),
        (paper_step, "Run one strategy cycle through HardRiskGate (queues HITL approval orders)."),
    ]
    if include_operator_tools or _mcp_operator_approve_enabled():
        tool_specs.append(
            (paper_approve, "Operator-only HITL approval/rejection for a queued paper order.")
        )
    for fn, desc in tool_specs:
        server.tool(description=desc)(fn)
    return server


def main() -> None:
    """Run the Yquant persistent MCP server over stdio transport."""
    create_mcp_server().run(transport="stdio")


if __name__ == "__main__":
    main()
