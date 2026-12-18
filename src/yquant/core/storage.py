# yquant/core/storage.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Crash-safe SQLite WAL ledger and research metadata repository.

Persists paper/live portfolio accounts, positions, settlement queues, orders,
fills, deterministic risk gate audit records, HITL approval tickets, NAV
snapshots, backtest runs, and anti-p-hacking experiment trial counters.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import threading
from typing import Any, Iterator, List, Optional

from yquant.core.config import get_db_path
from yquant.core.exceptions import StorageError
from yquant.core.models import (
    ApprovalRequest,
    ApprovalStatus,
    BacktestResult,
    ExperimentTrial,
    Fill,
    NAVSnapshot,
    Order,
    PaperExecutionState,
    PortfolioState,
    RiskEvaluation,
    utc_now,
)

_CURRENT_SCHEMA_VERSION = 2

_SCHEMA_V1_SQL = """
CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS accounts (
    account_id TEXT PRIMARY KEY,
    profile_name TEXT NOT NULL,
    state_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS orders (
    order_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    asset TEXT NOT NULL,
    side TEXT NOT NULL,
    qty REAL NOT NULL,
    status TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_orders_account_created ON orders(account_id, created_at);

CREATE TABLE IF NOT EXISTS fills (
    fill_id TEXT PRIMARY KEY,
    order_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    asset TEXT NOT NULL,
    side TEXT NOT NULL,
    qty REAL NOT NULL,
    price REAL NOT NULL,
    trade_date TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    filled_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_fills_account_date ON fills(account_id, trade_date);

CREATE TABLE IF NOT EXISTS risk_decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL,
    order_id TEXT NOT NULL,
    final_action TEXT NOT NULL,
    allowed INTEGER NOT NULL,
    payload_json TEXT NOT NULL,
    evaluated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_risk_account ON risk_decisions(account_id, evaluated_at);

CREATE TABLE IF NOT EXISTS approval_requests (
    approval_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    order_id TEXT NOT NULL,
    status TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    decided_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_approvals_account_status ON approval_requests(account_id, status);

CREATE TABLE IF NOT EXISTS nav_snapshots (
    account_id TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    equity REAL NOT NULL,
    cash REAL NOT NULL,
    settled_cash REAL NOT NULL,
    market_value REAL NOT NULL,
    drawdown_pct REAL NOT NULL,
    daily_return_pct REAL NOT NULL,
    PRIMARY KEY (account_id, trade_date)
);

CREATE TABLE IF NOT EXISTS backtest_runs (
    run_id TEXT PRIMARY KEY,
    strategy_name TEXT NOT NULL,
    profile_name TEXT NOT NULL,
    summary_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS experiment_trials (
    trial_id TEXT PRIMARY KEY,
    experiment_key TEXT NOT NULL,
    strategy_name TEXT NOT NULL,
    sharpe_ratio REAL NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_trials_experiment ON experiment_trials(experiment_key, created_at);
"""

_SCHEMA_V2_SQL = """
CREATE TABLE IF NOT EXISTS paper_execution_state (
    account_id TEXT PRIMARY KEY,
    fill_policy TEXT NOT NULL,
    last_processed_date TEXT,
    pending_intents_signal_date TEXT,
    payload_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


class SQLiteStorage:
    """Thread-safe WAL-mode SQLite persistence repository for Yquant."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        """Initialize the storage handle and apply pending schema migrations.

        Args:
            db_path: Optional explicit SQLite file path (or ``Path(":memory:")``
                is not recommended across connections; use a temporary file in
                tests). Defaults to ``~/.yquant/yquant.db``.
        """
        self.db_path = Path(db_path).expanduser().resolve() if db_path is not None else get_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._initialize_schema()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Execute multiple repository mutations inside one atomic SQLite transaction.

        Nested ``transaction()`` blocks reuse the active connection on the
        current thread and commit only when the outermost block exits without
        raising. Any exception rolls back every write performed in the unit of
        work.
        """
        depth = int(getattr(self._local, "tx_depth", 0))
        if depth > 0:
            self._local.tx_depth = depth + 1
            try:
                yield self._local.tx_conn
            finally:
                self._local.tx_depth = depth
            return

        conn = sqlite3.connect(str(self.db_path), timeout=30.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            conn.execute("BEGIN IMMEDIATE;")
            self._local.tx_conn = conn
            self._local.tx_depth = 1
            yield conn
            conn.execute("COMMIT;")
        except sqlite3.Error as exc:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise StorageError(f"SQLite transaction failed on {self.db_path}: {exc}") from exc
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
        finally:
            self._local.tx_depth = 0
            self._local.tx_conn = None
            conn.close()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        active_conn = getattr(self._local, "tx_conn", None)
        if active_conn is not None:
            try:
                yield active_conn
            except sqlite3.Error as exc:
                raise StorageError(f"SQLite operation failed on {self.db_path}: {exc}") from exc
            return

        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            yield conn
            conn.commit()
        except sqlite3.Error as exc:
            conn.rollback()
            raise StorageError(f"SQLite operation failed on {self.db_path}: {exc}") from exc
        finally:
            conn.close()

    def _initialize_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(_SCHEMA_V1_SQL)
            conn.executescript(_SCHEMA_V2_SQL)
            row = conn.execute("SELECT MAX(version) AS v FROM schema_version").fetchone()
            current = int(row["v"]) if row and row["v"] is not None else 0
            if current < _CURRENT_SCHEMA_VERSION:
                conn.execute(
                    "INSERT OR REPLACE INTO schema_version(version, applied_at) VALUES (?, ?)",
                    (_CURRENT_SCHEMA_VERSION, utc_now().isoformat()),
                )

    def get_schema_version(self) -> int:
        """Return the active SQLite schema version number."""
        with self._connect() as conn:
            row = conn.execute("SELECT MAX(version) AS v FROM schema_version").fetchone()
            return int(row["v"]) if row and row["v"] is not None else 0

    # ------------------------------------------------------------------
    # Accounts & PortfolioState
    # ------------------------------------------------------------------

    def save_account(self, state: PortfolioState) -> None:
        """Upsert a complete serialized :class:`PortfolioState`."""
        payload = state.model_dump_json()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO accounts (account_id, profile_name, state_json, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(account_id) DO UPDATE SET
                    profile_name = excluded.profile_name,
                    state_json = excluded.state_json,
                    updated_at = excluded.updated_at
                """,
                (state.account_id, state.profile_name, payload, utc_now().isoformat()),
            )

    def load_account(self, account_id: str) -> Optional[PortfolioState]:
        """Load a persisted :class:`PortfolioState`, or ``None`` if absent."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT state_json FROM accounts WHERE account_id = ?",
                (account_id,),
            ).fetchone()
        if row is None:
            return None
        return PortfolioState.model_validate_json(row["state_json"])

    def list_accounts(self) -> List[PortfolioState]:
        """Return all persisted paper/live accounts sorted by account ID."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT state_json FROM accounts ORDER BY account_id ASC"
            ).fetchall()
        return [PortfolioState.model_validate_json(r["state_json"]) for r in rows]

    def save_paper_execution_state(self, state: PaperExecutionState) -> None:
        """Upsert persisted replay cursor and queued next-open intents for an account."""
        payload = state.model_dump_json()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO paper_execution_state (
                    account_id, fill_policy, last_processed_date,
                    pending_intents_signal_date, payload_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(account_id) DO UPDATE SET
                    fill_policy = excluded.fill_policy,
                    last_processed_date = excluded.last_processed_date,
                    pending_intents_signal_date = excluded.pending_intents_signal_date,
                    payload_json = excluded.payload_json,
                    updated_at = excluded.updated_at
                """,
                (
                    state.account_id,
                    state.fill_policy.value,
                    state.last_processed_date.isoformat() if state.last_processed_date else None,
                    (
                        state.pending_intents_signal_date.isoformat()
                        if state.pending_intents_signal_date
                        else None
                    ),
                    payload,
                    utc_now().isoformat(),
                ),
            )

    def load_paper_execution_state(self, account_id: str) -> Optional[PaperExecutionState]:
        """Load persisted :class:`PaperExecutionState`, or ``None`` if absent."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM paper_execution_state WHERE account_id = ?",
                (account_id,),
            ).fetchone()
        if row is None:
            return None
        return PaperExecutionState.model_validate_json(row["payload_json"])

    def reset_account_execution_state(self, account_id: str) -> None:
        """Clear persisted execution cursor and queued intents when recreating an account."""
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM paper_execution_state WHERE account_id = ?",
                (account_id,),
            )

    # ------------------------------------------------------------------
    # Orders, Fills & Risk Audit Decisions
    # ------------------------------------------------------------------

    def save_order(self, order: Order) -> None:
        """Insert or update an :class:`Order` record."""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO orders (
                    order_id, account_id, asset, side, qty, status, payload_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(order_id) DO UPDATE SET
                    status = excluded.status,
                    qty = excluded.qty,
                    payload_json = excluded.payload_json
                """,
                (
                    order.order_id,
                    order.account_id,
                    order.asset.canonical,
                    order.side.value,
                    order.qty,
                    order.status.value,
                    order.model_dump_json(),
                    order.created_at.isoformat(),
                ),
            )

    def list_orders(self, account_id: str, limit: int = 100) -> List[Order]:
        """Return recent orders for *account_id* ordered newest-first."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT payload_json FROM orders
                WHERE account_id = ?
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (account_id, limit),
            ).fetchall()
        return [Order.model_validate_json(r["payload_json"]) for r in rows]

    def save_fill(self, fill: Fill) -> None:
        """Persist an executed :class:`Fill` record."""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO fills (
                    fill_id, order_id, account_id, asset, side, qty, price,
                    trade_date, payload_json, filled_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    fill.fill_id,
                    fill.order_id,
                    fill.account_id,
                    fill.asset.canonical,
                    fill.side.value,
                    fill.qty,
                    fill.price,
                    fill.trade_date.isoformat(),
                    fill.model_dump_json(),
                    fill.filled_at.isoformat(),
                ),
            )

    def list_fills(self, account_id: str, limit: int = 200) -> List[Fill]:
        """Return executed fills for *account_id* ordered newest-first."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT payload_json FROM fills
                WHERE account_id = ?
                ORDER BY filled_at DESC
                LIMIT ?
                """,
                (account_id, limit),
            ).fetchall()
        return [Fill.model_validate_json(r["payload_json"]) for r in rows]

    def save_risk_evaluation(self, account_id: str, evaluation: RiskEvaluation) -> None:
        """Append an immutable :class:`RiskEvaluation` audit log entry."""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO risk_decisions (
                    account_id, order_id, final_action, allowed, payload_json, evaluated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    account_id,
                    evaluation.order_id,
                    evaluation.final_action.value,
                    1 if evaluation.allowed else 0,
                    evaluation.model_dump_json(),
                    evaluation.evaluated_at.isoformat(),
                ),
            )

    def list_risk_evaluations(self, account_id: str, limit: int = 100) -> List[RiskEvaluation]:
        """Return recent risk evaluations for *account_id* newest-first."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT payload_json FROM risk_decisions
                WHERE account_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (account_id, limit),
            ).fetchall()
        return [RiskEvaluation.model_validate_json(r["payload_json"]) for r in rows]

    # ------------------------------------------------------------------
    # HITL Approval Queue
    # ------------------------------------------------------------------

    def save_approval_request(self, request: ApprovalRequest) -> None:
        """Insert or update a human-in-the-loop :class:`ApprovalRequest`."""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO approval_requests (
                    approval_id, account_id, order_id, status, payload_json, created_at, decided_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(approval_id) DO UPDATE SET
                    status = excluded.status,
                    payload_json = excluded.payload_json,
                    decided_at = excluded.decided_at
                """,
                (
                    request.approval_id,
                    request.account_id,
                    request.order.order_id,
                    request.status.value,
                    request.model_dump_json(),
                    request.created_at.isoformat(),
                    request.decided_at.isoformat() if request.decided_at else None,
                ),
            )

    def load_approval_request(self, approval_id: str) -> Optional[ApprovalRequest]:
        """Retrieve a single :class:`ApprovalRequest` by ID."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM approval_requests WHERE approval_id = ?",
                (approval_id,),
            ).fetchone()
        if row is None:
            return None
        return ApprovalRequest.model_validate_json(row["payload_json"])

    def list_approval_requests(
        self,
        account_id: Optional[str] = None,
        status: Optional[ApprovalStatus] = None,
    ) -> List[ApprovalRequest]:
        """List approval requests filtered optionally by *account_id* and *status*."""
        clauses: List[str] = []
        params: List[Any] = []
        if account_id is not None:
            clauses.append("account_id = ?")
            params.append(account_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status.value)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT payload_json FROM approval_requests {where} ORDER BY created_at DESC",
                params,
            ).fetchall()
        return [ApprovalRequest.model_validate_json(r["payload_json"]) for r in rows]

    # ------------------------------------------------------------------
    # NAV History, Backtest Runs & Anti-P-Hacking Experiment Trials
    # ------------------------------------------------------------------

    def save_nav_snapshot(self, snapshot: NAVSnapshot) -> None:
        """Upsert a daily mark-to-market :class:`NAVSnapshot`."""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO nav_snapshots (
                    account_id, trade_date, equity, cash, settled_cash,
                    market_value, drawdown_pct, daily_return_pct
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(account_id, trade_date) DO UPDATE SET
                    equity = excluded.equity,
                    cash = excluded.cash,
                    settled_cash = excluded.settled_cash,
                    market_value = excluded.market_value,
                    drawdown_pct = excluded.drawdown_pct,
                    daily_return_pct = excluded.daily_return_pct
                """,
                (
                    snapshot.account_id,
                    snapshot.trade_date.isoformat(),
                    snapshot.equity,
                    snapshot.cash,
                    snapshot.settled_cash,
                    snapshot.market_value,
                    snapshot.drawdown_pct,
                    snapshot.daily_return_pct,
                ),
            )

    def list_nav_snapshots(self, account_id: str) -> List[NAVSnapshot]:
        """Return chronological NAV snapshots for *account_id*."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT account_id, trade_date, equity, cash, settled_cash,
                       market_value, drawdown_pct, daily_return_pct
                FROM nav_snapshots
                WHERE account_id = ?
                ORDER BY trade_date ASC
                """,
                (account_id,),
            ).fetchall()
        return [
            NAVSnapshot(
                account_id=r["account_id"],
                trade_date=datetime.fromisoformat(r["trade_date"]).date(),
                equity=r["equity"],
                cash=r["cash"],
                settled_cash=r["settled_cash"],
                market_value=r["market_value"],
                drawdown_pct=r["drawdown_pct"],
                daily_return_pct=r["daily_return_pct"],
            )
            for r in rows
        ]

    def save_backtest_run(self, result: BacktestResult) -> None:
        """Persist a compact summary of a backtest run."""
        summary = {
            "run_id": result.run_id,
            "strategy_name": result.strategy_name,
            "strategy_params": result.strategy_params,
            "assets": result.assets,
            "start_date": result.start_date,
            "end_date": result.end_date,
            "profile_name": result.profile_name,
            "snapshot_id": result.snapshot_id,
            "metrics": result.metrics.model_dump(mode="json"),
        }
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO backtest_runs (
                    run_id, strategy_name, profile_name, summary_json, created_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    result.run_id,
                    result.strategy_name,
                    result.profile_name,
                    json.dumps(summary, ensure_ascii=False),
                    result.created_at.isoformat(),
                ),
            )

    def record_experiment_trial(self, trial: ExperimentTrial) -> int:
        """Record a strategy trial and return cumulative trial count for its experiment key."""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO experiment_trials (
                    trial_id, experiment_key, strategy_name, sharpe_ratio, payload_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    trial.trial_id,
                    trial.experiment_key,
                    trial.strategy_name,
                    trial.sharpe_ratio,
                    trial.model_dump_json(),
                    trial.created_at.isoformat(),
                ),
            )
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM experiment_trials WHERE experiment_key = ?",
                (trial.experiment_key,),
            ).fetchone()
            return int(row["cnt"]) if row else 1

    def count_experiment_trials(self, experiment_key: str) -> int:
        """Return total recorded trials for *experiment_key* (used for DSR)."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM experiment_trials WHERE experiment_key = ?",
                (experiment_key,),
            ).fetchone()
        return int(row["cnt"]) if row else 0

    def list_experiment_trials(self, experiment_key: str, limit: int = 50) -> List[ExperimentTrial]:
        """List recorded trials for *experiment_key* ordered newest-first."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT payload_json FROM experiment_trials
                WHERE experiment_key = ?
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (experiment_key, limit),
            ).fetchall()
        return [ExperimentTrial.model_validate_json(r["payload_json"]) for r in rows]
