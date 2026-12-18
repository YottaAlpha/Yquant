# yquant/engine/sandbox_worker.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Restricted subprocess worker for executing untrusted/AI-generated strategy code.

Provides defense-in-depth beyond fast pre-flight :class:`ASTSafetyGate` checks:
- Runs untrusted ``source_code`` in an isolated OS child process with a minimal
  sanitized environment (all broker, LLM, cloud, and DB credentials stripped).
- Confines working directory and ``YQUANT_HOME`` to an ephemeral empty temp dir
  so the worker has zero access to ``~/.yquant/yquant.db`` or local files.
- Enforces hard wall-clock timeouts (cross-platform) and POSIX CPU/memory
  rlimits where supported.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any, Dict, Optional, Tuple

from yquant.core.exceptions import StrategySafetyError
from yquant.core.models import BacktestConfig, BacktestResult, DiagnosticReport
from yquant.data.panel import MarketDataPanel
from yquant.data.snapshots import SnapshotStore
from yquant.engine.backtest import BacktestEngine
from yquant.engine.pitfalls import PitfallDetector
from yquant.strategy.safety import ASTSafetyGate

# Environment keys explicitly safe to forward so the Python interpreter can boot.
_SAFE_ENV_KEYS = (
    "PATH",
    "SYSTEMROOT",
    "COMSPEC",
    "PATHEXT",
    "WINDIR",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "PYTHONUTF8",
)

# Substrings that must NEVER enter the strategy worker environment.
_SENSITIVE_ENV_TOKENS = (
    "KEY",
    "SECRET",
    "TOKEN",
    "PASS",
    "CRED",
    "AUTH",
    "ALPACA",
    "IBKR",
    "OPENAI",
    "ANTHROPIC",
    "GEMINI",
    "TUSHARE",
    "AWS",
    "AZURE",
    "GCP",
    "DATABASE",
    "DB_URL",
    "COOKIE",
    "LIVE",
)


def build_sanitized_worker_env(sandbox_dir: Path) -> Dict[str, str]:
    """Construct a minimal, credential-stripped environment for the strategy worker."""
    env: Dict[str, str] = {}
    for key in _SAFE_ENV_KEYS:
        val = os.environ.get(key)
        if val is not None:
            env[key] = val

    # Ensure editable/dev checkouts resolve yquant cleanly without exposing arbitrary paths.
    pkg_parent = str(Path(__file__).resolve().parents[2])
    sandbox_home = sandbox_dir / "sandbox_home"
    sandbox_home.mkdir(parents=True, exist_ok=True)
    env["PYTHONPATH"] = pkg_parent
    env["PYTHONUTF8"] = "1"
    env["HOME"] = str(sandbox_home)
    env["USERPROFILE"] = str(sandbox_home)
    env["MPLCONFIGDIR"] = str(sandbox_home / ".matplotlib")
    env["TMP"] = str(sandbox_dir)
    env["TEMP"] = str(sandbox_dir)
    env["YQUANT_HOME"] = str(sandbox_dir / "yquant_home")
    env["YQUANT_ALLOW_LIVE"] = "false"
    env["YQUANT_SANDBOX_WORKER"] = "1"

    # Belt-and-suspenders guard: verify zero sensitive keys slipped through.
    for key in list(env.keys()):
        upper = key.upper()
        if key not in {"YQUANT_ALLOW_LIVE"} and any(tok in upper for tok in _SENSITIVE_ENV_TOKENS):
            del env[key]
    return env


def _apply_posix_resource_limits(timeout_seconds: float, max_memory_mb: int) -> None:
    """Apply soft/hard CPU and memory limits when running on POSIX platforms."""
    try:
        import resource  # type: ignore[import-not-found]
    except ImportError:
        return
    cpu_limit = max(2, int(timeout_seconds) + 2)
    try:
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_limit, cpu_limit))
    except (ValueError, OSError):
        pass
    mem_bytes = max(256, int(max_memory_mb)) * 1024 * 1024
    try:
        resource.setrlimit(resource.RLIMIT_AS, (mem_bytes, mem_bytes))
    except (ValueError, OSError):
        pass


def _run_worker_subprocess(
    payload: Dict[str, Any],
    panel: MarketDataPanel,
    *,
    timeout_seconds: float = 30.0,
    max_memory_mb: int = 1024,
) -> Dict[str, Any]:
    """Execute *payload* inside an isolated Python worker subprocess."""
    # Fast pre-flight AST validation before spawning a child process.
    report = ASTSafetyGate().validate(payload["source_code"], dry_instantiate=False)
    if not report.is_safe:
        details = "; ".join(f"[L{e.line} {e.code}] {e.message}" for e in report.errors)
        raise StrategySafetyError(f"Strategy safety gate rejected code: {details}")

    with tempfile.TemporaryDirectory(prefix="yquant_worker_") as tmp_dir_str:
        sandbox_dir = Path(tmp_dir_str)
        snap_root = sandbox_dir / "snapshots"
        snap_manifest = SnapshotStore(root_dir=snap_root).save(panel, snapshot_id="worker_panel")

        req_path = sandbox_dir / "request.json"
        resp_path = sandbox_dir / "response.json"
        worker_payload = {
            **payload,
            "snapshot_root": str(snap_root),
            "snapshot_id": snap_manifest.snapshot_id,
            "timeout_seconds": timeout_seconds,
            "max_memory_mb": max_memory_mb,
        }
        req_path.write_text(json.dumps(worker_payload, ensure_ascii=False), encoding="utf-8")

        env = build_sanitized_worker_env(sandbox_dir)
        cmd = [
            sys.executable,
            "-m",
            "yquant.engine.sandbox_worker",
            str(req_path),
            str(resp_path),
        ]
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(sandbox_dir),
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise StrategySafetyError(
                f"Isolated strategy worker exceeded {timeout_seconds:.1f}s timeout and was terminated."
            ) from exc

        if not resp_path.is_file():
            stderr = (proc.stderr or "").strip()
            raise StrategySafetyError(
                f"Isolated strategy worker exited with code {proc.returncode}: "
                f"{stderr or 'no response payload written'}"
            )

        data = json.loads(resp_path.read_text(encoding="utf-8"))
        if data.get("status") != "ok":
            raise StrategySafetyError(
                f"Isolated strategy worker rejected execution: {data.get('error', 'unknown error')}"
            )
        return data["result"]


def run_isolated_backtest(
    source_code: str,
    panel: MarketDataPanel,
    *,
    config: BacktestConfig,
    params: Optional[Dict[str, Any]] = None,
    class_name: Optional[str] = None,
    trials_count: int = 1,
    timeout_seconds: float = 30.0,
    max_memory_mb: int = 1024,
) -> BacktestResult:
    """Run an untrusted strategy's backtest inside the restricted worker subprocess."""
    raw = _run_worker_subprocess(
        {
            "mode": "backtest",
            "source_code": source_code,
            "class_name": class_name,
            "params": params or {},
            "config": config.model_dump(mode="json"),
            "trials_count": trials_count,
        },
        panel,
        timeout_seconds=timeout_seconds,
        max_memory_mb=max_memory_mb,
    )
    return BacktestResult.model_validate(raw["backtest"])


def run_isolated_diagnose(
    source_code: str,
    panel: MarketDataPanel,
    *,
    config: BacktestConfig,
    params: Optional[Dict[str, Any]] = None,
    class_name: Optional[str] = None,
    trials_count: int = 1,
    timeout_seconds: float = 45.0,
    max_memory_mb: int = 1024,
) -> Tuple[BacktestResult, DiagnosticReport]:
    """Run an untrusted strategy's 7-point diagnostic inside the restricted worker subprocess."""
    raw = _run_worker_subprocess(
        {
            "mode": "diagnose",
            "source_code": source_code,
            "class_name": class_name,
            "params": params or {},
            "config": config.model_dump(mode="json"),
            "trials_count": trials_count,
        },
        panel,
        timeout_seconds=timeout_seconds,
        max_memory_mb=max_memory_mb,
    )
    return (
        BacktestResult.model_validate(raw["backtest"]),
        DiagnosticReport.model_validate(raw["report"]),
    )


def _worker_main(argv: list[str]) -> int:
    if len(argv) < 3:
        sys.stderr.write("Usage: python -m yquant.engine.sandbox_worker <req.json> <resp.json>\n")
        return 2

    req_path = Path(argv[1])
    resp_path = Path(argv[2])
    try:
        req = json.loads(req_path.read_text(encoding="utf-8"))
        _apply_posix_resource_limits(
            float(req.get("timeout_seconds", 30.0)),
            int(req.get("max_memory_mb", 1024)),
        )
        panel = SnapshotStore(root_dir=Path(req["snapshot_root"])).load(req["snapshot_id"])
        cfg = BacktestConfig.model_validate(req["config"])
        cls = ASTSafetyGate().load_strategy_class(
            req["source_code"], class_name=req.get("class_name")
        )
        strat = cls(**(req.get("params") or {}))
        trials = int(req.get("trials_count", 1))

        if req["mode"] == "diagnose":
            bt_res, diag_rep = PitfallDetector().diagnose(
                strat, panel, config=cfg, trials_count=trials
            )
            result_payload = {
                "backtest": bt_res.model_dump(mode="json"),
                "report": diag_rep.model_dump(mode="json"),
            }
        else:
            bt_res = BacktestEngine().run(strat, panel, config=cfg, trials_count=trials)
            result_payload = {"backtest": bt_res.model_dump(mode="json")}

        resp_path.write_text(
            json.dumps({"status": "ok", "result": result_payload}, ensure_ascii=False),
            encoding="utf-8",
        )
        return 0
    except Exception as exc:
        resp_path.write_text(
            json.dumps({"status": "error", "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False),
            encoding="utf-8",
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(_worker_main(sys.argv))
