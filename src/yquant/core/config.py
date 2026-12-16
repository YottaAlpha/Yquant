# yquant/core/config.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Environment-first configuration and ``~/.yquant`` runtime path resolution.

Precedence mirrors Yquoter v0.5.0:
    1. Live system environment variables (``os.environ``)
    2. Local ``.env`` file discovered from current working directory
    3. Safe user-home defaults under ``~/.yquant/`` (never mutates cwd on import)
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, Optional

from dotenv import dotenv_values, find_dotenv

_cached_env: Optional[Dict[str, str]] = None


def reset_config() -> None:
    """Clear the cached ``.env`` map so subsequent lookups reload cleanly."""
    global _cached_env
    _cached_env = None


def _load_dotenv_map() -> Dict[str, str]:
    global _cached_env
    if _cached_env is None:
        dotenv_path = find_dotenv(usecwd=True)
        raw = dotenv_values(dotenv_path) if dotenv_path else {}
        _cached_env = {k: v for k, v in raw.items() if v is not None}
    return _cached_env


def get_env_setting(key: str, default: Optional[str] = None) -> Optional[str]:
    """Read a configuration setting with live ``os.environ`` precedence over ``.env``.

    Args:
        key: Environment variable name (e.g., ``"YQUANT_HOME"``).
        default: Fallback value if unset or empty in both ``os.environ`` and ``.env``.

    Returns:
        Resolved string value or *default*.
    """
    live = os.environ.get(key)
    if live is not None and live != "":
        return live
    return _load_dotenv_map().get(key, default)


def get_yquant_home() -> Path:
    """Return the root runtime directory for Yquant (default ``~/.yquant``)."""
    configured = get_env_setting("YQUANT_HOME")
    if configured:
        return Path(configured).expanduser().resolve()
    return (Path.home() / ".yquant").resolve()


def get_db_path() -> Path:
    """Return the SQLite ledger database path (default ``~/.yquant/yquant.db``)."""
    configured = get_env_setting("YQUANT_DB_PATH")
    if configured:
        return Path(configured).expanduser().resolve()
    return get_yquant_home() / "yquant.db"


def get_snapshot_dir() -> Path:
    """Return the immutable market data snapshot directory."""
    configured = get_env_setting("YQUANT_SNAPSHOT_DIR")
    if configured:
        return Path(configured).expanduser().resolve()
    return get_yquant_home() / "snapshots"


def get_log_dir() -> Path:
    """Return the optional file-logging directory."""
    configured = get_env_setting("YQUANT_LOG_DIR")
    if configured:
        return Path(configured).expanduser().resolve()
    return get_yquant_home() / "logs"


def get_reports_dir() -> Path:
    """Return the default directory for generated backtest and diagnostic reports."""
    configured = get_env_setting("YQUANT_REPORTS_DIR")
    if configured:
        return Path(configured).expanduser().resolve()
    return get_yquant_home() / "reports"


def allow_live_trading() -> bool:
    """Return True only when ``YQUANT_ALLOW_LIVE`` is explicitly set to ``1`` or ``true``."""
    raw = (get_env_setting("YQUANT_ALLOW_LIVE", "0") or "0").strip().lower()
    return raw in {"1", "true", "yes"}
