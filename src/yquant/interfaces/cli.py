# yquant/interfaces/cli.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Dual-mode Command-Line Interface for Yquant (human tables + strict ``--json``)."""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path
import shutil
import sys
from typing import Any, Dict, List, Optional, Sequence

from tabulate import tabulate
import yquoter

from yquant.core.config import allow_live_trading, get_db_path, get_snapshot_dir
from yquant.core.logger import setup_logging
from yquant.core.models import BacktestConfig
from yquant.core.storage import SQLiteStorage
from yquant.data.snapshots import SnapshotStore
from yquant.engine.reporting import render_html_report, render_markdown_report
from yquant.interfaces.sdk import (
    backtest as sdk_backtest,
    create_snapshot as sdk_create_snapshot,
    diagnose as sdk_diagnose,
    paper_approve as sdk_paper_approve,
    paper_create as sdk_paper_create,
    paper_status as sdk_paper_status,
    paper_step as sdk_paper_step,
    validate_strategy_code as sdk_validate_code,
)
from yquant.profiles.registry import list_profiles
from yquant.strategy.registry import list_strategies, render_strategy_template


# ----------------------------------------------------------------------
# Cross-Agent SKILL.md installation helpers (matching Yquoter v0.5.0)
# ----------------------------------------------------------------------


def get_bundled_skill_dir() -> Path:
    """Locate the packaged ``yquant`` cross-agent Skill directory."""
    pkg_dir = Path(__file__).resolve().parent / "skills" / "yquant"
    if (pkg_dir / "SKILL.md").is_file():
        return pkg_dir

    repo_dir = Path(__file__).resolve().parents[3] / "skills" / "yquant"
    if (repo_dir / "SKILL.md").is_file():
        return repo_dir

    raise FileNotFoundError("Bundled Yquant skill directory not found. Reinstall yquant.")


def resolve_skill_destinations(
    target: str = "agents",
    scope: str = "user",
    dest: Optional[str] = None,
    *,
    home_dir: Optional[Path] = None,
    cwd: Optional[Path] = None,
) -> List[Path]:
    """Compute cross-agent Skill installation paths for agents/claude/codex/all."""
    if dest:
        return [Path(dest).expanduser().resolve()]
    base = (home_dir or Path.home()) if scope == "user" else (cwd or Path.cwd())
    t = target.lower()
    if t == "agents":
        return [base / ".agents" / "skills" / "yquant"]
    if t == "claude":
        return [base / ".claude" / "skills" / "yquant"]
    if t == "codex":
        if scope == "user":
            return [base / ".codex" / "skills" / "yquant"]
        return [base / ".agents" / "skills" / "yquant"]
    if t == "all":
        return [
            base / ".agents" / "skills" / "yquant",
            base / ".claude" / "skills" / "yquant",
        ]
    raise ValueError(f"Unknown skill target '{target}'. Expected agents, claude, codex, or all.")


def install_skill(
    target: str = "agents",
    scope: str = "user",
    dest: Optional[str] = None,
    force: bool = False,
    *,
    home_dir: Optional[Path] = None,
    cwd: Optional[Path] = None,
) -> List[str]:
    """Copy bundled Yquant ``SKILL.md`` files into one or more agent skill paths."""
    src_dir = get_bundled_skill_dir()
    destinations = resolve_skill_destinations(
        target=target, scope=scope, dest=dest, home_dir=home_dir, cwd=cwd
    )
    installed: List[str] = []
    for dst in destinations:
        if dst.exists():
            if not force:
                raise FileExistsError(
                    f"Skill already installed at '{dst}'. Pass --force to overwrite."
                )
            shutil.rmtree(dst)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src_dir, dst)
        installed.append(str(dst))
    return installed


def uninstall_skill(
    target: str = "agents",
    scope: str = "user",
    dest: Optional[str] = None,
    *,
    home_dir: Optional[Path] = None,
    cwd: Optional[Path] = None,
) -> List[str]:
    """Remove installed Yquant skill directories if present."""
    destinations = resolve_skill_destinations(
        target=target, scope=scope, dest=dest, home_dir=home_dir, cwd=cwd
    )
    removed: List[str] = []
    for dst in destinations:
        if dst.exists():
            shutil.rmtree(dst)
            removed.append(str(dst))
    return removed


# ----------------------------------------------------------------------
# Dual-mode output formatting
# ----------------------------------------------------------------------


def _emit_ok(data: Any, *, as_json: bool, text_override: Optional[str] = None, **extra: Any) -> int:
    if as_json:
        envelope: Dict[str, Any] = {"status": "ok", "data": data}
        envelope.update({k: v for k, v in extra.items() if v is not None})
        print(json.dumps(envelope, default=str, ensure_ascii=False))
        return 0
    if text_override is not None:
        print(text_override)
        return 0
    if isinstance(data, str):
        print(data)
        return 0
    if isinstance(data, list):
        if not data:
            print("(no records)")
            return 0
        if isinstance(data[0], dict):
            print(tabulate(data, headers="keys", tablefmt="github"))
            return 0
    print(json.dumps(data, indent=2, default=str, ensure_ascii=False))
    return 0


def _emit_error(message: str, *, as_json: bool) -> int:
    if as_json:
        print(json.dumps({"status": "error", "error": message}, ensure_ascii=False))
    else:
        print(f"Error: {message}", file=sys.stderr)
    return 1


def _parse_kv_params(items: Optional[List[str]]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for raw in items or []:
        if "=" not in raw:
            raise ValueError(f"Invalid --param '{raw}'. Expected key=value.")
        k, v = raw.split("=", 1)
        k = k.strip()
        v_s = v.strip()
        if v_s.lower() in {"true", "false"}:
            out[k] = v_s.lower() == "true"
        else:
            try:
                out[k] = int(v_s)
            except ValueError:
                try:
                    out[k] = float(v_s)
                except ValueError:
                    out[k] = v_s
    return out


# ----------------------------------------------------------------------
# Subcommand handlers
# ----------------------------------------------------------------------


def _cmd_status(args: argparse.Namespace) -> int:
    data = {
        "yquant_version": "0.1.0",
        "yquoter_version": getattr(yquoter, "__version__", "unknown"),
        "python_version": sys.version.split()[0],
        "db_path": str(get_db_path()),
        "snapshot_dir": str(get_snapshot_dir()),
        "allow_live_trading": allow_live_trading(),
        "profiles": [p.name for p in list_profiles()],
        "strategies": [s["name"] for s in list_strategies()],
        "snapshots_count": len(SnapshotStore().list_snapshots()),
    }
    return _emit_ok(data, as_json=args.json)


def _cmd_profiles(args: argparse.Namespace) -> int:
    items = [p.model_dump(mode="json") for p in list_profiles()]
    return _emit_ok(items, as_json=args.json, count=len(items))


def _cmd_new_strategy(args: argparse.Namespace) -> int:
    code = render_strategy_template(args.name, template=args.template)
    out_path = Path(args.output or f"{args.name.lower()}.py").expanduser().resolve()
    if out_path.exists() and not args.force:
        raise FileExistsError(f"File '{out_path}' already exists. Pass --force to overwrite.")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(code, encoding="utf-8")
    return _emit_ok(
        {"path": str(out_path), "template": args.template, "class_name": args.name},
        as_json=args.json,
        text_override=f"Created starter strategy at {out_path} (template: {args.template})",
    )


def _cmd_snapshot(args: argparse.Namespace) -> int:
    if args.snap_action == "list":
        items = [m.model_dump(mode="json") for m in SnapshotStore().list_snapshots()]
        return _emit_ok(items, as_json=args.json, count=len(items))
    manifest = sdk_create_snapshot(
        args.symbols,
        start=args.start,
        end=args.end,
        snapshot_id=args.id,
        profile=args.profile,
        include_filings=not args.no_filings,
        use_mock=args.mock,
    )
    return _emit_ok(manifest.model_dump(mode="json"), as_json=args.json)


def _cmd_validate(args: argparse.Namespace) -> int:
    file_path = Path(args.file).expanduser().resolve()
    source = file_path.read_text(encoding="utf-8")
    report = sdk_validate_code(source, dry_instantiate=True)
    return _emit_ok(report.model_dump(mode="json"), as_json=args.json)


def _cmd_backtest(args: argparse.Namespace) -> int:
    params = _parse_kv_params(args.param)
    cfg = BacktestConfig(
        profile_name=args.profile,
        initial_cash=args.cash,
        max_position_weight=args.max_weight,
    )
    res = sdk_backtest(
        args.strategy,
        symbols=args.symbols,
        start=args.start,
        end=args.end,
        profile=args.profile,
        initial_cash=args.cash,
        params=params or None,
        config=cfg,
        snapshot_id=args.snapshot,
        use_mock=args.mock,
    )
    if args.report:
        out_path = Path(args.report).expanduser().resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        content = (
            render_html_report(res)
            if out_path.suffix.lower() == ".html"
            else render_markdown_report(res)
        )
        out_path.write_text(content, encoding="utf-8")
    payload = {
        "run_id": res.run_id,
        "strategy_name": res.strategy_name,
        "profile_name": res.profile_name,
        "assets": res.assets,
        "start_date": res.start_date,
        "end_date": res.end_date,
        "metrics": res.metrics.model_dump(mode="json"),
    }
    return _emit_ok(payload, as_json=args.json)


def _cmd_diagnose(args: argparse.Namespace) -> int:
    params = _parse_kv_params(args.param)
    cfg = BacktestConfig(
        profile_name=args.profile,
        initial_cash=args.cash,
        max_position_weight=args.max_weight,
    )
    res, report = sdk_diagnose(
        args.strategy,
        symbols=args.symbols,
        start=args.start,
        end=args.end,
        profile=args.profile,
        initial_cash=args.cash,
        params=params or None,
        config=cfg,
        snapshot_id=args.snapshot,
        record_trial=not args.no_record,
        use_mock=args.mock,
    )
    if args.report:
        out_path = Path(args.report).expanduser().resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        content = (
            render_html_report(res, report)
            if out_path.suffix.lower() == ".html"
            else render_markdown_report(res, report)
        )
        out_path.write_text(content, encoding="utf-8")
    return _emit_ok(
        report.model_dump(mode="json"),
        as_json=args.json,
        text_override=report.summary(),
    )


def _cmd_paper(args: argparse.Namespace) -> int:
    act = args.paper_action
    if act == "create":
        state = sdk_paper_create(
            args.account,
            profile=args.profile,
            initial_cash=args.cash,
            overwrite=args.force,
        )
        return _emit_ok(state.model_dump(mode="json"), as_json=args.json)
    if act == "status":
        status = sdk_paper_status(args.account)
        return _emit_ok(status, as_json=args.json)
    if act == "step":
        params = _parse_kv_params(args.param)
        summary = sdk_paper_step(
            args.account,
            args.strategy,
            symbols=args.symbols,
            start=args.start,
            end=args.end,
            as_of=args.as_of,
            params=params or None,
            snapshot_id=args.snapshot,
            require_approval=args.require_approval,
            fill_policy=args.fill_policy,
            use_mock=args.mock,
        )
        return _emit_ok(summary.model_dump(mode="json"), as_json=args.json)
    if act in {"approve", "reject"}:
        outcome = sdk_paper_approve(
            args.approval_id,
            approve=(act == "approve"),
            decided_by=args.by,
            note=args.note,
            expected_account_id=getattr(args, "account", None),
            expected_qty=getattr(args, "qty", None),
            expected_limit_price=getattr(args, "limit_price", None),
            reprice_if_stale=bool(getattr(args, "reprice_if_stale", False)),
            operator_channel="cli",
        )
        return _emit_ok(outcome, as_json=args.json)
    if act == "ledger":
        store = SQLiteStorage()
        fills = [f.model_dump(mode="json") for f in store.list_fills(args.account, limit=args.limit)]
        return _emit_ok(fills, as_json=args.json, count=len(fills))
    raise ValueError(f"Unknown paper action: {act}")


def _cmd_skill(args: argparse.Namespace) -> int:
    act = args.skill_action
    if act == "install":
        paths = install_skill(
            target=args.target, scope=args.scope, dest=args.dest, force=args.force
        )
        return _emit_ok({"installed": paths}, as_json=args.json)
    if act == "uninstall":
        removed = uninstall_skill(target=args.target, scope=args.scope, dest=args.dest)
        return _emit_ok({"removed": removed}, as_json=args.json)
    if act == "check":
        bundled = get_bundled_skill_dir()
        targets = resolve_skill_destinations(target="all", scope=args.scope)
        status = [
            {"path": str(p), "installed": (p / "SKILL.md").is_file()}
            for p in targets
        ]
        return _emit_ok({"bundled_dir": str(bundled), "targets": status}, as_json=args.json)
    raise ValueError(f"Unknown skill action: {act}")


def build_parser() -> argparse.ArgumentParser:
    """Build the Yquant argument parser."""
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Emit strict JSON envelope to stdout (logs stay on stderr).",
    )

    parser = argparse.ArgumentParser(
        prog="yquant",
        description="Yquant: local-first, beginner-friendly, agent-native quant platform.",
        parents=[common],
    )
    parser.set_defaults(json=False)
    sub = parser.add_subparsers(dest="command", required=True)

    p_status = sub.add_parser("status", parents=[common], help="Inspect Yquant runtime readiness.")
    p_status.set_defaults(func=_cmd_status)

    p_profiles = sub.add_parser("profiles", parents=[common], help="List market & account profiles.")
    p_profiles.set_defaults(func=_cmd_profiles)

    p_new = sub.add_parser("new-strategy", parents=[common], help="Scaffold a beginner strategy file.")
    p_new.add_argument("name", help="Strategy class name (e.g., MyTrendStrategy).")
    p_new.add_argument(
        "--template",
        default="sma_cross",
        choices=["sma_cross", "rsi_reversion", "momentum_rotation"],
    )
    p_new.add_argument("-o", "--output", default=None, help="Output .py path.")
    p_new.add_argument("--force", action="store_true")
    p_new.set_defaults(func=_cmd_new_strategy)

    p_val = sub.add_parser("validate", parents=[common], help="Run ASTSafetyGate on a strategy file.")
    p_val.add_argument("file", help="Path to Python strategy file.")
    p_val.set_defaults(func=_cmd_validate)

    p_snap = sub.add_parser("snapshot", parents=[common], help="Create or list frozen market snapshots.")
    snap_sub = p_snap.add_subparsers(dest="snap_action", required=True)
    p_snap_list = snap_sub.add_parser("list", parents=[common], help="List saved snapshots.")
    p_snap_list.set_defaults(func=_cmd_snapshot)
    p_snap_create = snap_sub.add_parser("create", parents=[common], help="Create a new snapshot.")
    p_snap_create.add_argument("--symbols", required=True, help="Comma-separated symbols (e.g. us:AAPL,us:MSFT).")
    p_snap_create.add_argument("--start", required=True)
    p_snap_create.add_argument("--end", default=None)
    p_snap_create.add_argument("--profile", default="us_small_cash")
    p_snap_create.add_argument("--id", default=None)
    p_snap_create.add_argument("--no-filings", action="store_true")
    p_snap_create.add_argument("--mock", action="store_true")
    p_snap_create.set_defaults(func=_cmd_snapshot)

    for cmd_name, handler in (("backtest", _cmd_backtest), ("diagnose", _cmd_diagnose)):
        p = sub.add_parser(cmd_name, parents=[common], help=f"Run {cmd_name} on a strategy.")
        p.add_argument("strategy", help="Built-in name (sma_cross) or local .py[:Class] path.")
        p.add_argument("--symbols", default=None, help="Comma-separated symbols.")
        p.add_argument("--start", default=None)
        p.add_argument("--end", default=None)
        p.add_argument("--snapshot", default=None, help="Use a pinned snapshot ID.")
        p.add_argument("--profile", default="us_small_cash")
        p.add_argument("--cash", type=float, default=10000.0)
        p.add_argument("--max-weight", type=float, default=1.0)
        p.add_argument("--param", action="append", help="Override strategy param as key=value.")
        p.add_argument("--report", default=None, help="Write Markdown (.md) or HTML (.html) report.")
        p.add_argument("--mock", action="store_true", help="Use offline deterministic mock data.")
        if cmd_name == "diagnose":
            p.add_argument("--no-record", action="store_true", help="Skip recording trial in SQLite.")
        p.set_defaults(func=handler)

    p_paper = sub.add_parser("paper", parents=[common], help="Manage persistent local PaperBroker accounts.")
    paper_sub = p_paper.add_subparsers(dest="paper_action", required=True)
    pp_create = paper_sub.add_parser("create", parents=[common])
    pp_create.add_argument("account")
    pp_create.add_argument("--profile", default="us_small_cash")
    pp_create.add_argument("--cash", type=float, default=10000.0)
    pp_create.add_argument("--force", action="store_true")
    pp_create.set_defaults(func=_cmd_paper)

    pp_status = paper_sub.add_parser("status", parents=[common])
    pp_status.add_argument("account")
    pp_status.set_defaults(func=_cmd_paper)

    pp_step = paper_sub.add_parser("step", parents=[common])
    pp_step.add_argument("account")
    pp_step.add_argument("--strategy", required=True)
    pp_step.add_argument("--symbols", default=None)
    pp_step.add_argument("--start", default=None)
    pp_step.add_argument("--end", default=None)
    pp_step.add_argument("--as-of", default=None, help="Trading date (YYYY-MM-DD) to process.")
    pp_step.add_argument("--snapshot", default=None)
    pp_step.add_argument("--param", action="append")
    pp_step.add_argument(
        "--fill-policy",
        default="next_open",
        choices=["next_open", "same_close"],
        help="Order execution timing relative to signal generation (default: next_open).",
    )
    pp_step.add_argument("--require-approval", action="store_true")
    pp_step.add_argument("--mock", action="store_true")
    pp_step.set_defaults(func=_cmd_paper)

    for act in ("approve", "reject"):
        pp_dec = paper_sub.add_parser(act, parents=[common])
        pp_dec.add_argument("approval_id")
        pp_dec.add_argument("--by", default="human")
        pp_dec.add_argument("--note", default="")
        if act == "approve":
            pp_dec.add_argument("--account", default=None, help="Verify exact account ID.")
            pp_dec.add_argument("--qty", type=float, default=None, help="Verify exact share qty.")
            pp_dec.add_argument(
                "--limit-price", type=float, default=None, help="Verify exact limit price."
            )
            pp_dec.add_argument(
                "--reprice-if-stale",
                action="store_true",
                help="Re-price and re-run HardRiskGate if ticket expired.",
            )
        pp_dec.set_defaults(func=_cmd_paper)

    pp_ledger = paper_sub.add_parser("ledger", parents=[common])
    pp_ledger.add_argument("account")
    pp_ledger.add_argument("--limit", type=int, default=30)
    pp_ledger.set_defaults(func=_cmd_paper)

    p_skill = sub.add_parser("skill", parents=[common], help="Install or check the cross-agent SKILL.md.")
    skill_sub = p_skill.add_subparsers(dest="skill_action", required=True)
    for act in ("install", "uninstall", "check"):
        ps = skill_sub.add_parser(act, parents=[common])
        if act in {"install", "uninstall"}:
            ps.add_argument("--target", default="agents", choices=["agents", "claude", "codex", "all"])
            ps.add_argument("--dest", default=None)
        if act == "install":
            ps.add_argument("--force", action="store_true")
        ps.add_argument("--scope", default="user", choices=["user", "project"])
        ps.set_defaults(func=_cmd_skill)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI entry point returning POSIX exit code."""
    setup_logging(level=logging.WARNING)
    raw_args = list(argv) if argv is not None else sys.argv[1:]
    want_json = "--json" in raw_args
    parser = build_parser()
    try:
        parsed = parser.parse_args(raw_args)
    except SystemExit as exc:
        code = int(exc.code) if isinstance(exc.code, int) else 1
        if code != 0 and want_json:
            return _emit_error("Invalid CLI arguments.", as_json=True)
        return code

    try:
        return parsed.func(parsed)
    except Exception as exc:
        return _emit_error(f"{type(exc).__name__}: {exc}", as_json=getattr(parsed, "json", want_json))


if __name__ == "__main__":
    raise SystemExit(main())
